package com.department.borrowing.data.session;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.os.Build;
import android.view.WindowManager;

import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;

import com.department.borrowing.ui.LoginActivity;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.KeyStore;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.List;

/** Device verification of SD-2 secure session storage and authentication screen protections. */
@RunWith(AndroidJUnit4.class)
public class KeystoreTokenStoreInstrumentationTest {

    private static final String ACCESS_TOKEN = "access-secret-token-phase2-9f4c1a";
    private static final String REFRESH_TOKEN = "refresh-secret-token-phase2-7b2d8e";
    private static final String KEY_ALIAS = "borrowing.auth.session.v1";

    private Context context;
    private KeystoreTokenStore store;

    @Before
    public void setUp() throws Exception {
        context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        store = new KeystoreTokenStore(context);
        store.clear();
    }

    @After
    public void tearDown() throws Exception {
        store.clear();
    }

    @Test
    public void savedSessionRoundTripsAndPersistsAcrossStoreInstances() throws Exception {
        AuthSession original = sampleSession();
        store.save(original);

        AuthSession loaded = store.load();
        assertNotNull(loaded);
        assertEquals(ACCESS_TOKEN, loaded.accessToken());
        assertEquals(REFRESH_TOKEN, loaded.refreshToken());
        assertEquals(original.accessExpiresAt(), loaded.accessExpiresAt());
        assertEquals(original.refreshExpiresAt(), loaded.refreshExpiresAt());
        assertEquals("student1", loaded.user().username());
        assertEquals("STUDENT", loaded.user().role());
        assertEquals(List.of("BORROW_REQUEST"), loaded.user().permissions());

        AuthSession reloaded = new KeystoreTokenStore(context).load();
        assertNotNull(reloaded);
        assertEquals(ACCESS_TOKEN, reloaded.accessToken());
        assertEquals(original.refreshExpiresAt(), reloaded.refreshExpiresAt());
    }

    @Test
    public void ciphertextFileAndAppStorageContainNoTokenPlaintext() throws Exception {
        store.save(sampleSession());

        File sessionFile = new File(context.getFilesDir(), "auth_session.bin");
        assertTrue(sessionFile.exists());
        byte[] storedBytes = Files.readAllBytes(sessionFile.toPath());
        assertFalse(containsAscii(storedBytes, ACCESS_TOKEN));
        assertFalse(containsAscii(storedBytes, REFRESH_TOKEN));
        assertFalse(containsAscii(storedBytes, "student1"));
        assertFalse(containsAscii(storedBytes, "STUDENT"));
        assertTrue(storedBytes.length > 6);
        assertEquals('B', storedBytes[0]);
        assertEquals('A', storedBytes[1]);

        assertNoPlaintextInDirectory(context.getFilesDir());
        assertNoPlaintextInDirectory(new File(context.getApplicationInfo().dataDir, "shared_prefs"));
        assertNoPlaintextInDirectory(new File(context.getApplicationInfo().dataDir, "databases"));
    }

    @Test
    public void keyIsNonExportableKeystoreEntryRemovedOnClear() throws Exception {
        store.save(sampleSession());
        KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
        keyStore.load(null);
        assertTrue(keyStore.containsAlias(KEY_ALIAS));
        assertTrue(keyStore.entryInstanceOf(
                KEY_ALIAS, KeyStore.SecretKeyEntry.class));

        store.clear();

        assertNull(store.load());
        assertFalse(new File(context.getFilesDir(), "auth_session.bin").exists());
        assertFalse(new File(context.getFilesDir(), "auth_session.bin.tmp").exists());
        keyStore.load(null);
        assertFalse(keyStore.containsAlias(KEY_ALIAS));
    }

    @Test
    public void corruptedCiphertextFailsClosed() throws Exception {
        File sessionFile = new File(context.getFilesDir(), "auth_session.bin");
        try (FileOutputStream output = new FileOutputStream(sessionFile)) {
            output.write("BAUTH1\u000cnot-a-valid-encrypted-session".getBytes(StandardCharsets.US_ASCII));
        }

        assertThrows(TokenStoreException.class, store::load);
    }

    @Test
    public void loginScreenSetsFlagSecure() {
        Instrumentation instrumentation = InstrumentationRegistry.getInstrumentation();
        Intent intent = new Intent(context, LoginActivity.class);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        Activity activity = instrumentation.startActivitySync(intent);
        try {
            int flags = activity.getWindow().getAttributes().flags;
            assertTrue((flags & WindowManager.LayoutParams.FLAG_SECURE) != 0);
        } finally {
            instrumentation.runOnMainSync(activity::finish);
        }
    }

    @Test
    public void applicationDisallowsBackupAndCleartextTraffic() {
        ApplicationInfo info = context.getApplicationInfo();
        assertEquals(0, info.flags & ApplicationInfo.FLAG_ALLOW_BACKUP);
        assertEquals(0, info.flags & ApplicationInfo.FLAG_USES_CLEARTEXT_TRAFFIC);
    }

    private static AuthSession sampleSession() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MILLIS);
        TokenPair tokens = new TokenPair(
                ACCESS_TOKEN,
                REFRESH_TOKEN,
                now.plusSeconds(900),
                now.plusSeconds(604800));
        UserProfile profile = new UserProfile(
                7L,
                "student1",
                "Student One",
                "student1@example.edu",
                "STUDENT",
                null,
                true,
                List.of("BORROW_REQUEST"));
        return new AuthSession(tokens, profile);
    }

    private static void assertNoPlaintextInDirectory(File directory) throws Exception {
        if (directory == null || !directory.exists()) {
            return;
        }
        File[] children = directory.listFiles();
        if (children == null) {
            return;
        }
        for (File child : children) {
            if (child.isDirectory()) {
                assertNoPlaintextInDirectory(child);
            } else {
                byte[] bytes = Files.readAllBytes(child.toPath());
                assertFalse(child.getName(), containsAscii(bytes, ACCESS_TOKEN));
                assertFalse(child.getName(), containsAscii(bytes, REFRESH_TOKEN));
            }
        }
    }

    private static boolean containsAscii(byte[] haystack, String needle) {
        byte[] target = needle.getBytes(StandardCharsets.US_ASCII);
        outer:
        for (int i = 0; i <= haystack.length - target.length; i++) {
            for (int j = 0; j < target.length; j++) {
                if (haystack[i + j] != target[j]) {
                    continue outer;
                }
            }
            return true;
        }
        return false;
    }
}
