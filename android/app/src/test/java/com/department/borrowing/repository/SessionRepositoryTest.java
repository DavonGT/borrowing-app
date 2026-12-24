package com.department.borrowing.repository;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.TokenPair;
import com.department.borrowing.data.session.UserProfile;
import com.department.borrowing.testutil.TestFakes;
import com.department.borrowing.testutil.TestFakes.FakeAuthApi;
import com.department.borrowing.testutil.TestFakes.FakeTokenStore;
import com.department.borrowing.testutil.TestFakes.MutableClock;
import com.department.borrowing.testutil.TestFakes.RecordingCleaner;

import org.junit.Before;
import org.junit.Test;

import java.time.Instant;

public class SessionRepositoryTest {

    private static final Instant NOW = Instant.parse("2026-12-22T10:00:00Z");
    private static final Instant ACCESS_FUTURE = Instant.parse("2026-12-22T10:15:00Z");
    private static final Instant REFRESH_FUTURE = Instant.parse("2026-12-29T10:00:00Z");
    private static final Instant ACCESS_PAST = Instant.parse("2026-12-22T09:45:00Z");
    private static final Instant REFRESH_PAST = Instant.parse("2026-12-20T10:00:00Z");

    private FakeAuthApi api;
    private FakeTokenStore store;
    private RecordingCleaner cleaner;
    private MutableClock clock;
    private SessionRepository repository;
    private UserProfile student;

    @Before
    public void setUp() {
        api = new FakeAuthApi();
        store = new FakeTokenStore();
        cleaner = new RecordingCleaner();
        clock = new MutableClock(NOW);
        student = TestFakes.profile("STUDENT");
        repository = new SessionRepository(api, store, cleaner, clock);
    }

    private static AuthSession session(String access, String refresh) {
        return TestFakes.session(access, refresh, ACCESS_FUTURE, REFRESH_FUTURE,
                TestFakes.profile("STUDENT"));
    }

    @Test
    public void loginSuccessClearsPreviousAccountDataAndPersistsSession() {
        AuthSession issued = session("access-1", "refresh-1");
        api.loginResult = ApiResult.success(issued);
        store.session = session("old-access", "old-refresh");

        ApiResult<AuthSession> result = repository.login(" student ", "secret");

        assertTrue(result.isSuccess());
        assertEquals("student", api.lastUsername);
        assertEquals("secret", api.lastPassword);
        assertEquals(1, cleaner.calls);
        assertEquals(1, store.saveCount);
        assertEquals("access-1", store.session.accessToken());
    }

    @Test
    public void loginInvalidCredentialsDoesNotPersistOrClearData() {
        api.loginResult = TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401,
                "INVALID_CREDENTIALS", "Invalid username or password.");

        ApiResult<AuthSession> result = repository.login("student", "wrong");

        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, result.outcome());
        assertEquals("INVALID_CREDENTIALS", result.code());
        assertEquals(0, store.saveCount);
        assertEquals(0, cleaner.calls);
        assertNull(store.session);
    }

    @Test
    public void loginStorageFailureReturnsStorageError() {
        api.loginResult = ApiResult.success(session("access-1", "refresh-1"));
        store.failSave = true;

        ApiResult<AuthSession> result = repository.login("student", "secret");

        assertEquals(ApiResult.Outcome.SERVER_ERROR, result.outcome());
        assertEquals(SessionRepository.CODE_STORAGE_ERROR, result.code());
        assertNull(store.session);
    }

    @Test
    public void loginCleanupFailureReturnsStorageErrorAndDoesNotPersist() {
        api.loginResult = ApiResult.success(session("access-1", "refresh-1"));
        cleaner.fail = true;

        ApiResult<AuthSession> result = repository.login("student", "secret");

        assertEquals(SessionRepository.CODE_STORAGE_ERROR, result.code());
        assertEquals(0, store.saveCount);
        assertNull(store.session);
    }

    @Test
    public void restoreReturnsValidStoredSessionWithoutNetwork() {
        AuthSession stored = session("access-1", "refresh-1");
        store.session = stored;

        ApiResult<AuthSession> result = repository.restoreSession();

        assertTrue(result.isSuccess());
        assertEquals("access-1", result.value().accessToken());
        assertEquals(0, api.refreshCalls);
        assertEquals(0, store.saveCount);
    }

    @Test
    public void restoreWithNoSessionRequiresSignIn() {
        ApiResult<AuthSession> result = repository.restoreSession();

        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, result.outcome());
        assertEquals(SessionRepository.CODE_NO_SESSION, result.code());
    }

    @Test
    public void restoreRefreshesExpiredAccessTokenAndPersistsRotation() {
        store.session = TestFakes.session("old-access", "refresh-1", ACCESS_PAST,
                REFRESH_FUTURE, student);
        api.refreshResult = TestFakes.tokenPair(
                "new-access", "refresh-2", ACCESS_FUTURE, REFRESH_FUTURE);

        ApiResult<AuthSession> result = repository.restoreSession();

        assertTrue(result.isSuccess());
        assertEquals(1, api.refreshCalls);
        assertEquals("refresh-1", api.lastRefreshToken);
        assertEquals("new-access", result.value().accessToken());
        assertEquals("refresh-2", result.value().refreshToken());
        assertEquals("Student One", result.value().user().fullName());
        assertEquals("new-access", store.session.accessToken());
        assertEquals("refresh-2", store.session.refreshToken());
        assertEquals(1, store.saveCount);
    }

    @Test
    public void restoreClearsExpiredRefreshTokenWithoutCallingNetwork() {
        store.session = TestFakes.session("old-access", "old-refresh", ACCESS_PAST,
                REFRESH_PAST, student);

        ApiResult<AuthSession> result = repository.restoreSession();

        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, result.outcome());
        assertEquals(SessionRepository.CODE_SESSION_EXPIRED, result.code());
        assertEquals(0, api.refreshCalls);
        assertNull(store.session);
        assertTrue(store.clearCount > 0);
    }

    @Test
    public void restoreRefreshNetworkFailureRetainsCredentials() {
        AuthSession stored = TestFakes.session("old-access", "refresh-1", ACCESS_PAST,
                REFRESH_FUTURE, student);
        store.session = stored;
        api.refreshResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0, "NETWORK_ERROR", "Offline");

        ApiResult<AuthSession> result = repository.restoreSession();

        assertEquals(ApiResult.Outcome.NETWORK_ERROR, result.outcome());
        assertNotNull(store.session);
        assertEquals("refresh-1", store.session.refreshToken());
        assertEquals(0, store.clearCount);
    }

    @Test
    public void restoreRefreshRejectedClearsCredentials() {
        store.session = TestFakes.session("old-access", "refresh-1", ACCESS_PAST,
                REFRESH_FUTURE, student);
        api.refreshResult = TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401,
                "REFRESH_TOKEN_EXPIRED", "Refresh token expired.");

        ApiResult<AuthSession> result = repository.restoreSession();

        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, result.outcome());
        assertEquals("REFRESH_TOKEN_EXPIRED", result.code());
        assertNull(store.session);
    }

    @Test
    public void executeAuthenticatedAttachesAccessTokenAndReturnsValue() {
        store.session = session("access-1", "refresh-1");
        api.meResult = ApiResult.success(student);

        ApiResult<UserProfile> result = repository.executeAuthenticated(api::me);

        assertTrue(result.isSuccess());
        assertEquals("access-1", api.meTokens.get(0));
        assertEquals(1, api.meCalls);
    }

    @Test
    public void executeAuthenticatedRefreshesProactivelyWhenAccessExpired() {
        store.session = TestFakes.session("old-access", "refresh-1", ACCESS_PAST,
                REFRESH_FUTURE, student);
        api.refreshResult = TestFakes.tokenPair(
                "new-access", "refresh-2", ACCESS_FUTURE, REFRESH_FUTURE);
        api.meResult = ApiResult.success(student);

        ApiResult<UserProfile> result = repository.executeAuthenticated(api::me);

        assertTrue(result.isSuccess());
        assertEquals(1, api.refreshCalls);
        assertEquals("new-access", api.meTokens.get(0));
    }

    @Test
    public void executeAuthenticatedRefreshesOnceAfterTokenRejectionAndRetries() {
        store.session = session("access-1", "refresh-1");
        api.refreshResult = TestFakes.tokenPair(
                "access-2", "refresh-2", ACCESS_FUTURE, REFRESH_FUTURE);
        api.meBehavior = (token, call) -> {
            if ("access-1".equals(token)) {
                return TestFakes.failure(ApiResult.Outcome.AUTHENTICATION_ERROR, 401,
                        "TOKEN_EXPIRED", "Access token expired.");
            }
            return ApiResult.success(student);
        };

        ApiResult<UserProfile> result = repository.executeAuthenticated(api::me);

        assertTrue(result.isSuccess());
        assertEquals(1, api.refreshCalls);
        assertEquals(2, api.meCalls);
        assertEquals("access-1", api.meTokens.get(0));
        assertEquals("access-2", api.meTokens.get(1));
        assertEquals("refresh-2", store.session.refreshToken());
    }

    @Test
    public void executeAuthenticatedDoesNotRefreshTwiceWhenAnotherCallAlreadyRotated() {
        store.session = session("access-1", "refresh-1");
        AuthSession alreadyRotated = session("access-2", "refresh-2");
        api.meBehavior = (token, call) -> {
            if ("access-1".equals(token)) {
                store.session = alreadyRotated;
                return TestFakes.failure(ApiResult.Outcome.AUTHENTICATION_ERROR, 401,
                        "TOKEN_EXPIRED", "Access token expired.");
            }
            return ApiResult.success(student);
        };

        ApiResult<UserProfile> result = repository.executeAuthenticated(api::me);

        assertTrue(result.isSuccess());
        assertEquals(0, api.refreshCalls);
        assertEquals("access-2", api.meTokens.get(1));
        assertEquals("refresh-2", store.session.refreshToken());
    }

    @Test
    public void executeAuthenticatedRefreshFailureClearsCredentialsOrRetainsOnNetwork() {
        store.session = session("access-1", "refresh-1");
        api.meBehavior = (token, call) -> TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401, "TOKEN_EXPIRED", "Expired.");
        api.refreshResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0, "NETWORK_ERROR", "Offline");

        ApiResult<UserProfile> network = repository.executeAuthenticated(api::me);
        assertEquals(ApiResult.Outcome.NETWORK_ERROR, network.outcome());
        assertNotNull(store.session);
        assertEquals(1, api.meCalls);

        api.refreshResult = TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401,
                "INVALID_REFRESH_TOKEN", "Invalid refresh token.");
        ApiResult<UserProfile> rejected = repository.executeAuthenticated(api::me);
        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, rejected.outcome());
        assertNull(store.session);
    }

    @Test
    public void executeAuthenticatedWithoutSessionFailsWithoutNetworkCall() {
        ApiResult<UserProfile> result = repository.executeAuthenticated(api::me);

        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, result.outcome());
        assertEquals(SessionRepository.CODE_NO_SESSION, result.code());
        assertEquals(0, api.meCalls);
    }

    @Test
    public void getCurrentUserRefreshesStoredProfile() {
        store.session = session("access-1", "refresh-1");
        UserProfile staff = TestFakes.profile("STAFF", "APPROVE_REQUEST");
        api.meResult = ApiResult.success(staff);

        ApiResult<UserProfile> result = repository.getCurrentUser();

        assertTrue(result.isSuccess());
        assertEquals("STAFF", result.value().role());
        assertEquals("STAFF", store.session.user().role());
        assertTrue(store.session.user().hasPermission("APPROVE_REQUEST"));
    }

    @Test
    public void logoutRevokesServerSessionAndClearsLocalCredentialsAndData() {
        store.session = session("access-1", "refresh-1");
        api.logoutResult = ApiResult.success(204, null);

        ApiResult<Void> result = repository.logout();

        assertTrue(result.isSuccess());
        assertEquals(1, api.logoutCalls);
        assertEquals("access-1", api.logoutTokens.get(0));
        assertNull(store.session);
        assertEquals(1, cleaner.calls);
        assertTrue(store.clearCount > 0);
    }

    @Test
    public void logoutWithRejectedServerTokenStillClearsLocalState() {
        store.session = session("access-1", "refresh-1");
        api.logoutResult = TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401,
                "INVALID_TOKEN", "Invalid token.");

        ApiResult<Void> result = repository.logout();

        assertTrue(result.isSuccess());
        assertNull(store.session);
        assertEquals(1, cleaner.calls);
    }

    @Test
    public void offlineLogoutClearsLocalStateAndReportsServerSessionWarning() {
        store.session = session("access-1", "refresh-1");
        api.logoutResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0, "NETWORK_ERROR", "Offline");

        ApiResult<Void> result = repository.logout();

        assertFalse(result.isSuccess());
        assertEquals(ApiResult.Outcome.NETWORK_ERROR, result.outcome());
        assertEquals(SessionRepository.CODE_LOGOUT_OFFLINE, result.code());
        assertTrue(result.message().toLowerCase().contains("server session"));
        assertNull(store.session);
        assertEquals(1, cleaner.calls);
    }

    @Test
    public void logoutWithExpiredAccessRefreshesBeforeRevoking() {
        store.session = TestFakes.session("old-access", "refresh-1", ACCESS_PAST,
                REFRESH_FUTURE, student);
        api.refreshResult = TestFakes.tokenPair(
                "new-access", "refresh-2", ACCESS_FUTURE, REFRESH_FUTURE);
        api.logoutResult = ApiResult.success(204, null);

        ApiResult<Void> result = repository.logout();

        assertTrue(result.isSuccess());
        assertEquals(1, api.refreshCalls);
        assertEquals("new-access", api.logoutTokens.get(0));
        assertNull(store.session);
    }

    @Test
    public void corruptedTokenStoreLoadClearsAndReturnsStorageError() {
        store.failLoad = true;

        ApiResult<AuthSession> result = repository.restoreSession();

        assertEquals(SessionRepository.CODE_STORAGE_ERROR, result.code());
        assertTrue(store.clearCount > 0);
    }
}
