package com.department.borrowing.integration;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assume.assumeTrue;

import com.department.borrowing.data.remote.ApiClient;
import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.remote.HttpAuthApi;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.TokenPair;
import com.department.borrowing.data.session.TokenStore;
import com.department.borrowing.data.session.TokenStoreException;
import com.department.borrowing.data.session.UserProfile;
import com.department.borrowing.repository.LocalDataCleaner;
import com.department.borrowing.repository.SessionRepository;
import com.google.gson.Gson;
import com.google.gson.JsonObject;

import org.junit.Before;
import org.junit.BeforeClass;
import org.junit.Test;

import java.io.FileInputStream;
import java.io.InputStream;
import java.security.KeyStore;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.time.Clock;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.List;

import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.TrustManagerFactory;
import javax.net.ssl.X509TrustManager;

import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;

/**
 * End-to-end authentication test against the Django backend over HTTPS.
 *
 * <p>Enabled when {@code BORROWING_IT_BASE_URL} and {@code BORROWING_IT_CA_CERT} are supplied by
 * {@code scripts/run_android_auth_integration.py}. Otherwise skipped; no test-only trust manager
 * is compiled into production code.</p>
 */
public class AuthIntegrationTest {

    private static final String PASSWORD = "valid-password-123";

    private static String baseUrl;
    private static X509TrustManager trustManager;

    private InMemoryTokenStore store;
    private CountingCleaner cleaner;
    private HttpAuthApi api;
    private SessionRepository repository;

    @BeforeClass
    public static void configureFromEnvironment() throws Exception {
        baseUrl = System.getenv("BORROWING_IT_BASE_URL");
        String caCertPath = System.getenv("BORROWING_IT_CA_CERT");
        assumeTrue("Integration server not configured", baseUrl != null && !baseUrl.trim().isEmpty());
        assumeTrue("Integration CA certificate not configured", caCertPath != null && !caCertPath.trim().isEmpty());
        baseUrl = baseUrl.trim();
        if (!baseUrl.endsWith("/")) {
            baseUrl = baseUrl + "/";
        }
        trustManager = trustManagerFor(caCertPath.trim());
    }

    @Before
    public void setUp() {
        SSLContext sslContext;
        try {
            sslContext = SSLContext.getInstance("TLS");
            sslContext.init(null, new TrustManager[]{trustManager}, null);
        } catch (Exception e) {
            throw new AssertionError("TLS setup failed", e);
        }
        OkHttpClient client = new OkHttpClient.Builder()
                .sslSocketFactory(sslContext.getSocketFactory(), trustManager)
                .connectTimeout(java.time.Duration.ofSeconds(10))
                .readTimeout(java.time.Duration.ofSeconds(15))
                .writeTimeout(java.time.Duration.ofSeconds(15))
                .callTimeout(java.time.Duration.ofSeconds(30))
                .retryOnConnectionFailure(false)
                .build();
        api = new HttpAuthApi(new ApiClient(baseUrl, client, new Gson()));
        store = new InMemoryTokenStore();
        cleaner = new CountingCleaner();
        repository = new SessionRepository(api, store, cleaner, Clock.systemUTC());
    }

    @Test
    public void studentLoginAuthenticatedRequestAndLogoutRevokesServerSession() {
        ApiResult<AuthSession> login = repository.login("student", PASSWORD);
        assertTrue(login.isSuccess());
        AuthSession session = login.value();
        assertEquals("student", session.user().username());
        assertEquals("STUDENT", session.user().role());
        assertEquals("STUDENT", session.user().borrowerType());
        assertTrue(session.user().permissions().isEmpty());
        assertEquals(1, store.saveCalls);
        assertEquals(1, cleaner.calls);

        ApiResult<UserProfile> me = repository.getCurrentUser();
        assertTrue(debug(me), me.isSuccess());
        assertEquals("student", me.value().username());
        assertEquals("STUDENT", me.value().role());
        assertEquals(1, store.session.user().id());

        ApiResult<Void> logout = repository.logout();
        assertTrue(logout.isSuccess());
        assertNull(store.session);
        assertEquals(2, cleaner.calls);

        ApiResult<UserProfile> revoked = api.me(session.accessToken());
        assertFalse(revoked.isSuccess());
        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, revoked.outcome());
        assertEquals(401, revoked.httpStatus());

        ApiResult<AuthSession> restore = repository.restoreSession();
        assertFalse(restore.isSuccess());
        assertEquals(SessionRepository.CODE_NO_SESSION, restore.code());
    }

    @Test
    public void invalidCredentialsAreRejectedWithoutStoringSession() {
        ApiResult<AuthSession> result = repository.login("student", "wrong-password-999");
        assertFalse(result.isSuccess());
        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, result.outcome());
        assertEquals(401, result.httpStatus());
        assertEquals("INVALID_CREDENTIALS", result.code());
        assertNull(store.session);
        assertEquals(0, store.saveCalls);
    }

    @Test
    public void adminMobileLoginIsRefusedAndTokensIssuedByServerAreEnforced() {
        ApiResult<AuthSession> result = repository.login("admin", PASSWORD);
        assertFalse(result.isSuccess());
        assertEquals(ApiResult.Outcome.PERMISSION_DENIED, result.outcome());
        assertEquals(403, result.httpStatus());
        assertEquals("ADMIN_MOBILE_NOT_PERMITTED", result.code());
        assertNull(store.session);

        ApiResult<UserProfile> anonymous = api.me("not-a-real-token");
        assertFalse(anonymous.isSuccess());
        assertEquals(debug(anonymous), ApiResult.Outcome.AUTHENTICATION_ERROR, anonymous.outcome());
        assertEquals(401, anonymous.httpStatus());

        ApiResult<Void> unauthorizedLogout = api.logout("not-a-real-token");
        assertFalse(unauthorizedLogout.isSuccess());
        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, unauthorizedLogout.outcome());
        assertEquals(401, unauthorizedLogout.httpStatus());
    }

    @Test
    public void staffReceivesOnlyEffectiveServerPermissionsAndClientRoleIsIgnored() throws Exception {
        ApiResult<AuthSession> login = repository.login("staff", PASSWORD);
        assertTrue(login.isSuccess());
        UserProfile staff = login.value().user();
        assertEquals("STAFF", staff.role());
        assertEquals(List.of("APPROVE_REQUEST"), staff.permissions());
        assertTrue(staff.hasPermission("APPROVE_REQUEST"));
        assertFalse(staff.hasPermission("MANAGE_USERS"));

        SSLContext sslContext = SSLContext.getInstance("TLS");
        sslContext.init(null, new TrustManager[]{trustManager}, null);
        OkHttpClient rawClient = new OkHttpClient.Builder()
                .sslSocketFactory(sslContext.getSocketFactory(), trustManager)
                .build();
        JsonObject payload = new JsonObject();
        payload.addProperty("username", "student");
        payload.addProperty("password", PASSWORD);
        payload.addProperty("role", "ADMIN");
        Request request = new Request.Builder()
                .url(baseUrl + "api/v1/auth/login/")
                .post(RequestBody.create(payload.toString(), MediaType.get("application/json")))
                .build();
        try (Response response = rawClient.newCall(request).execute()) {
            assertEquals(400, response.code());
            String body = response.body().string();
            assertTrue(body.contains("VALIDATION_ERROR"));
            assertFalse(body.contains("access_token"));
        }
    }

    @Test
    public void expiredAccessTokenIsRefreshedRotatedAndPersisted() {
        ApiResult<AuthSession> login = repository.login("student", PASSWORD);
        assertTrue(login.isSuccess());
        AuthSession issued = login.value();
        TokenPair expiredAccess = new TokenPair(
                issued.accessToken(),
                issued.refreshToken(),
                Instant.now().minus(60, ChronoUnit.SECONDS),
                issued.refreshExpiresAt());
        store.session = issued.withTokens(expiredAccess);
        int savesBefore = store.saveCalls;

        ApiResult<AuthSession> restored = repository.restoreSession();
        assertTrue(debug(restored), restored.isSuccess());
        AuthSession refreshed = restored.value();
        assertNotEquals(issued.accessToken(), refreshed.accessToken());
        assertNotEquals(issued.refreshToken(), refreshed.refreshToken());
        assertFalse(refreshed.isAccessExpired(Instant.now()));
        assertEquals(issued.user().username(), refreshed.user().username());
        assertEquals(savesBefore + 1, store.saveCalls);
        assertEquals(refreshed.accessToken(), store.session.accessToken());
        assertEquals(refreshed.refreshToken(), store.session.refreshToken());

        ApiResult<UserProfile> me = api.me(refreshed.accessToken());
        assertTrue(debug(me), me.isSuccess());
        assertEquals("student", me.value().username());

        ApiResult<TokenPair> reuse = api.refresh(issued.refreshToken());
        assertFalse(reuse.isSuccess());
        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, reuse.outcome());
    }

    private static String debug(ApiResult<?> result) {
        return "outcome=" + result.outcome() + " status=" + result.httpStatus()
                + " code=" + result.code() + " message=" + result.message();
    }

    private static X509TrustManager trustManagerFor(String caCertPath) throws Exception {
        CertificateFactory factory = CertificateFactory.getInstance("X.509");
        Certificate certificate;
        try (InputStream input = new FileInputStream(caCertPath)) {
            certificate = factory.generateCertificate(input);
        }
        assertTrue(certificate instanceof X509Certificate);
        KeyStore keyStore = KeyStore.getInstance(KeyStore.getDefaultType());
        keyStore.load(null, null);
        keyStore.setCertificateEntry("integration-ca", certificate);
        TrustManagerFactory tmf = TrustManagerFactory.getInstance(
                TrustManagerFactory.getDefaultAlgorithm());
        tmf.init(keyStore);
        for (TrustManager manager : tmf.getTrustManagers()) {
            if (manager instanceof X509TrustManager) {
                return (X509TrustManager) manager;
            }
        }
        throw new IllegalStateException("No X509TrustManager available");
    }

    private static final class InMemoryTokenStore implements TokenStore {
        AuthSession session;
        int saveCalls;

        @Override
        public synchronized AuthSession load() throws TokenStoreException {
            return session;
        }

        @Override
        public synchronized void save(AuthSession session) throws TokenStoreException {
            saveCalls++;
            this.session = session;
        }

        @Override
        public synchronized void clear() throws TokenStoreException {
            session = null;
        }
    }

    private static final class CountingCleaner implements LocalDataCleaner {
        int calls;

        @Override
        public void clearUserScopedData() {
            calls++;
        }
    }
}
