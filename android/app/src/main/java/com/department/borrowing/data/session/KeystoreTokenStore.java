package com.department.borrowing.data.session;

import android.content.Context;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

import com.google.gson.Gson;
import com.google.gson.JsonParseException;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.time.Instant;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Android Keystore-backed session storage (SECURITY.md SD-2).
 *
 * <p>An application-private AES-256 key is held in the Android Keystore (non-exportable) and
 * encrypts a small token file with AES-GCM. The key and file are removed on explicit clear.
 * Plaintext credentials are never written to preferences, Room, logs, or external storage.</p>
 */
public final class KeystoreTokenStore implements TokenStore {

    private static final String KEYSTORE_PROVIDER = "AndroidKeyStore";
    private static final String KEY_ALIAS = "borrowing.auth.session.v1";
    private static final String TRANSFORMATION = "AES/GCM/NoPadding";
    private static final String FILE_NAME = "auth_session.bin";
    private static final int GCM_TAG_BITS = 128;
    private static final int IV_BYTES = 12;
    private static final byte[] MAGIC = "BAUTH1".getBytes(StandardCharsets.US_ASCII);
    private static final int MAX_FILE_BYTES = 64 * 1024;

    private final File sessionFile;
    private final File tempFile;
    private final Gson gson;

    public KeystoreTokenStore(Context context) {
        File directory = context.getApplicationContext().getFilesDir();
        this.sessionFile = new File(directory, FILE_NAME);
        this.tempFile = new File(directory, FILE_NAME + ".tmp");
        this.gson = new Gson();
    }

    @Override
    public synchronized AuthSession load() throws TokenStoreException {
        if (!sessionFile.exists()) {
            return null;
        }
        try {
            byte[] payload = readFile(sessionFile);
            if (payload.length < MAGIC.length + 1 + IV_BYTES + 1
                    || payload.length > MAX_FILE_BYTES) {
                throw new TokenStoreException("Stored session has an invalid format");
            }
            if (!startsWithMagic(payload)) {
                throw new TokenStoreException("Stored session has an unsupported format");
            }
            int ivLength = payload[MAGIC.length] & 0xFF;
            if (ivLength != IV_BYTES) {
                throw new TokenStoreException("Stored session has an invalid nonce");
            }
            int ivStart = MAGIC.length + 1;
            byte[] iv = Arrays.copyOfRange(payload, ivStart, ivStart + ivLength);
            byte[] ciphertext = Arrays.copyOfRange(payload, ivStart + ivLength, payload.length);

            SecretKey key = existingKey();
            if (key == null) {
                throw new TokenStoreException("Session encryption key is missing");
            }
            Cipher cipher = Cipher.getInstance(TRANSFORMATION);
            cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(GCM_TAG_BITS, iv));
            cipher.updateAAD(MAGIC);
            byte[] plaintext = cipher.doFinal(ciphertext);
            StoredSession stored = gson.fromJson(
                    new String(plaintext, StandardCharsets.UTF_8), StoredSession.class);
            return toSession(stored);
        } catch (TokenStoreException e) {
            throw e;
        } catch (GeneralSecurityException | IOException | JsonParseException
                | IllegalArgumentException | NullPointerException e) {
            throw new TokenStoreException("Stored session could not be read", e);
        }
    }

    @Override
    public synchronized void save(AuthSession session) throws TokenStoreException {
        if (session == null) {
            throw new TokenStoreException("Session is required");
        }
        try {
            byte[] plaintext = gson.toJson(toStored(session)).getBytes(StandardCharsets.UTF_8);
            SecretKey key = getOrCreateKey();
            Cipher cipher = Cipher.getInstance(TRANSFORMATION);
            cipher.init(Cipher.ENCRYPT_MODE, key);
            cipher.updateAAD(MAGIC);
            byte[] ciphertext = cipher.doFinal(plaintext);
            byte[] iv = cipher.getIV();
            if (iv == null || iv.length != IV_BYTES) {
                throw new GeneralSecurityException("Unexpected AES-GCM nonce length");
            }

            ByteArrayOutputStream output = new ByteArrayOutputStream();
            output.write(MAGIC);
            output.write(iv.length);
            output.write(iv);
            output.write(ciphertext);
            writeAtomically(output.toByteArray());
        } catch (GeneralSecurityException | IOException e) {
            throw new TokenStoreException("Session could not be stored securely", e);
        }
    }

    @Override
    public synchronized void clear() throws TokenStoreException {
        boolean failed = false;
        if (sessionFile.exists() && !sessionFile.delete()) {
            failed = true;
        }
        if (tempFile.exists() && !tempFile.delete()) {
            failed = true;
        }
        try {
            KeyStore keyStore = KeyStore.getInstance(KEYSTORE_PROVIDER);
            keyStore.load(null);
            if (keyStore.containsAlias(KEY_ALIAS)) {
                keyStore.deleteEntry(KEY_ALIAS);
            }
        } catch (GeneralSecurityException | IOException e) {
            failed = true;
        }
        if (failed) {
            throw new TokenStoreException("Stored credentials could not be fully cleared");
        }
    }

    private void writeAtomically(byte[] bytes) throws IOException {
        File directory = sessionFile.getParentFile();
        if (directory != null && !directory.exists() && !directory.mkdirs()) {
            throw new IOException("Session directory is unavailable");
        }
        try (FileOutputStream stream = new FileOutputStream(tempFile, false)) {
            stream.write(bytes);
            stream.flush();
            stream.getFD().sync();
        }
        try {
            Files.move(
                    tempFile.toPath(),
                    sessionFile.toPath(),
                    StandardCopyOption.REPLACE_EXISTING,
                    StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
            Files.move(
                    tempFile.toPath(),
                    sessionFile.toPath(),
                    StandardCopyOption.REPLACE_EXISTING);
        }
    }

    private static byte[] readFile(File file) throws IOException {
        try (FileInputStream input = new FileInputStream(file);
             ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[4096];
            int total = 0;
            int read;
            while ((read = input.read(buffer)) != -1) {
                total += read;
                if (total > MAX_FILE_BYTES) {
                    throw new IOException("Stored session is too large");
                }
                output.write(buffer, 0, read);
            }
            return output.toByteArray();
        }
    }

    private static boolean startsWithMagic(byte[] payload) {
        if (payload.length < MAGIC.length) {
            return false;
        }
        for (int i = 0; i < MAGIC.length; i++) {
            if (payload[i] != MAGIC[i]) {
                return false;
            }
        }
        return true;
    }

    private static SecretKey existingKey() throws GeneralSecurityException, IOException {
        KeyStore keyStore = KeyStore.getInstance(KEYSTORE_PROVIDER);
        keyStore.load(null);
        java.security.Key key = keyStore.getKey(KEY_ALIAS, null);
        if (key instanceof SecretKey) {
            return (SecretKey) key;
        }
        return null;
    }

    private static SecretKey getOrCreateKey() throws GeneralSecurityException, IOException {
        SecretKey existing = existingKey();
        if (existing != null) {
            return existing;
        }
        KeyGenerator generator = KeyGenerator.getInstance(
                KeyProperties.KEY_ALGORITHM_AES, KEYSTORE_PROVIDER);
        KeyGenParameterSpec spec = new KeyGenParameterSpec.Builder(
                KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .build();
        generator.init(spec);
        return generator.generateKey();
    }

    private static StoredSession toStored(AuthSession session) {
        StoredSession stored = new StoredSession();
        stored.accessToken = session.accessToken();
        stored.refreshToken = session.refreshToken();
        stored.accessExpiresAtEpochMillis = session.accessExpiresAt().toEpochMilli();
        stored.refreshExpiresAtEpochMillis = session.refreshExpiresAt().toEpochMilli();
        UserProfile user = session.user();
        stored.userId = user.id();
        stored.username = user.username();
        stored.fullName = user.fullName();
        stored.email = user.email();
        stored.role = user.role();
        stored.borrowerType = user.borrowerType();
        stored.userActive = user.isActive();
        stored.permissions = user.permissions();
        return stored;
    }

    private static AuthSession toSession(StoredSession stored) throws TokenStoreException {
        if (stored == null
                || isBlank(stored.accessToken)
                || isBlank(stored.refreshToken)
                || isBlank(stored.username)
                || isBlank(stored.role)) {
            throw new TokenStoreException("Stored session is incomplete");
        }
        if (stored.accessExpiresAtEpochMillis <= 0 || stored.refreshExpiresAtEpochMillis <= 0) {
            throw new TokenStoreException("Stored session expiry is invalid");
        }
        UserProfile profile = new UserProfile(
                stored.userId,
                stored.username,
                stored.fullName == null ? stored.username : stored.fullName,
                stored.email,
                stored.role,
                stored.borrowerType,
                stored.userActive,
                stored.permissions);
        TokenPair tokens = new TokenPair(
                stored.accessToken,
                stored.refreshToken,
                Instant.ofEpochMilli(stored.accessExpiresAtEpochMillis),
                Instant.ofEpochMilli(stored.refreshExpiresAtEpochMillis));
        return new AuthSession(tokens, profile);
    }

    private static boolean isBlank(String value) {
        return value == null || value.trim().isEmpty();
    }

    private static final class StoredSession {
        String accessToken;
        String refreshToken;
        long accessExpiresAtEpochMillis;
        long refreshExpiresAtEpochMillis;
        long userId;
        String username;
        String fullName;
        String email;
        String role;
        String borrowerType;
        boolean userActive;
        java.util.List<String> permissions;
    }
}
