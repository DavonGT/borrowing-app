package com.department.borrowing.repository;

import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.remote.AuthApi;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.TokenPair;
import com.department.borrowing.data.session.TokenStore;
import com.department.borrowing.data.session.TokenStoreException;
import com.department.borrowing.data.session.UserProfile;

import java.time.Clock;
import java.time.Instant;
import java.util.Objects;

/**
 * Owns the authenticated session lifecycle: login, restore, refresh, authenticated calls, and
 * logout. All methods perform blocking I/O and must be invoked off the main thread.
 */
public final class SessionRepository {

    public static final String CODE_NO_SESSION = "NO_SESSION";
    public static final String CODE_SESSION_EXPIRED = "SESSION_EXPIRED";
    public static final String CODE_STORAGE_ERROR = "STORAGE_ERROR";
    public static final String CODE_LOGOUT_OFFLINE = "LOGOUT_OFFLINE";
    public static final String CODE_LOGOUT_SERVER_UNAVAILABLE = "LOGOUT_SERVER_UNAVAILABLE";

    private static final String STORAGE_ERROR_MESSAGE =
            "Saved sign-in data could not be accessed. Please sign in again.";
    private static final String LOGOUT_OFFLINE_MESSAGE =
            "Signed out on this device. The server session may remain active until it expires.";
    private static final String LOGOUT_SERVER_UNAVAILABLE_MESSAGE =
            "Signed out on this device. The server could not confirm sign-out; the server session "
                    + "may remain active until it expires.";

    public interface AuthenticatedCall<T> {
        ApiResult<T> execute(String accessToken);
    }

    private final AuthApi authApi;
    private final TokenStore tokenStore;
    private final LocalDataCleaner localDataCleaner;
    private final Clock clock;
    private final Object refreshLock = new Object();

    public SessionRepository(
            AuthApi authApi,
            TokenStore tokenStore,
            LocalDataCleaner localDataCleaner,
            Clock clock) {
        this.authApi = Objects.requireNonNull(authApi, "authApi");
        this.tokenStore = Objects.requireNonNull(tokenStore, "tokenStore");
        this.localDataCleaner = Objects.requireNonNull(localDataCleaner, "localDataCleaner");
        this.clock = Objects.requireNonNull(clock, "clock");
    }

    /** Authenticates with username/password and persists only the issued session. */
    public ApiResult<AuthSession> login(String username, String password) {
        String normalizedUsername = username == null ? "" : username.trim();
        ApiResult<AuthSession> result = authApi.login(normalizedUsername, password);
        if (!result.isSuccess()) {
            return result;
        }
        try {
            // A new sign-in must never expose a previous account's cached or queued data.
            localDataCleaner.clearUserScopedData();
            tokenStore.save(result.value());
        } catch (TokenStoreException e) {
            return storageFailure();
        } catch (Exception e) {
            return storageFailure();
        }
        return result;
    }

    /** Restores a persisted session, refreshing an expired access token when required. */
    public ApiResult<AuthSession> restoreSession() {
        AuthSession stored;
        try {
            stored = tokenStore.load();
        } catch (TokenStoreException e) {
            clearStoredSessionQuietly();
            return storageFailure();
        }
        if (stored == null) {
            return authenticationFailure(CODE_NO_SESSION, "Sign in required.");
        }
        Instant now = clock.instant();
        if (stored.isRefreshExpired(now)) {
            if (!clearCredentials()) {
                return storageFailure();
            }
            return sessionExpiredFailure();
        }
        if (!stored.isAccessExpired(now)) {
            return ApiResult.success(stored);
        }
        return refreshWithSession(stored);
    }

    /** Runs a protected API call, refreshing once on access-token rejection. */
    public <T> ApiResult<T> executeAuthenticated(AuthenticatedCall<T> call) {
        AuthSession current;
        try {
            current = tokenStore.load();
        } catch (TokenStoreException e) {
            clearStoredSessionQuietly();
            return storageFailure();
        }
        if (current == null) {
            return authenticationFailure(CODE_NO_SESSION, "Sign in required.");
        }
        if (current.isRefreshExpired(clock.instant())) {
            if (!clearCredentials()) {
                return storageFailure();
            }
            return sessionExpiredFailure();
        }
        if (current.isAccessExpired(clock.instant())) {
            ApiResult<AuthSession> refreshed = refreshIfNeeded(current.accessToken());
            if (!refreshed.isSuccess()) {
                return failureFrom(refreshed);
            }
            current = refreshed.value();
        }
        ApiResult<T> result = call.execute(current.accessToken());
        if (result.outcome() != ApiResult.Outcome.AUTHENTICATION_ERROR) {
            return result;
        }
        ApiResult<AuthSession> refreshed = refreshIfNeeded(current.accessToken());
        if (!refreshed.isSuccess()) {
            return failureFrom(refreshed);
        }
        return call.execute(refreshed.value().accessToken());
    }

    /** Fetches the current account profile and refreshes the stored copy. */
    public ApiResult<UserProfile> getCurrentUser() {
        ApiResult<UserProfile> result = executeAuthenticated(authApi::me);
        if (!result.isSuccess()) {
            return result;
        }
        try {
            AuthSession latest = tokenStore.load();
            if (latest != null) {
                tokenStore.save(latest.withUser(result.value()));
            }
        } catch (TokenStoreException e) {
            return storageFailure();
        }
        return result;
    }

    /**
     * Revokes the server session when reachable and always clears local credentials and
     * user-scoped data. An offline logout reports a warning while still signing out locally.
     */
    public ApiResult<Void> logout() {
        AuthSession stored = null;
        try {
            stored = tokenStore.load();
        } catch (TokenStoreException e) {
            clearStoredSessionQuietly();
        }

        ApiResult<Void> serverResult = null;
        if (stored != null && !stored.isRefreshExpired(clock.instant())) {
            String accessToken = stored.accessToken();
            if (stored.isAccessExpired(clock.instant())) {
                ApiResult<TokenPair> refreshed = authApi.refresh(stored.refreshToken());
                if (refreshed.isSuccess()) {
                    accessToken = refreshed.value().accessToken();
                } else {
                    serverResult = failureFrom(refreshed);
                    accessToken = null;
                }
            }
            if (accessToken != null) {
                serverResult = authApi.logout(accessToken);
            }
        }

        boolean credentialsCleared = clearCredentials();
        boolean dataCleared = clearLocalData();
        if (!credentialsCleared || !dataCleared) {
            return storageFailure();
        }
        if (serverResult == null || serverResult.isSuccess()) {
            return ApiResult.success(null);
        }
        if (serverResult.outcome() == ApiResult.Outcome.NETWORK_ERROR) {
            return ApiResult.failure(
                    ApiResult.Outcome.NETWORK_ERROR,
                    0,
                    CODE_LOGOUT_OFFLINE,
                    LOGOUT_OFFLINE_MESSAGE,
                    null,
                    null);
        }
        if (serverResult.outcome() == ApiResult.Outcome.AUTHENTICATION_ERROR
                || serverResult.outcome() == ApiResult.Outcome.PERMISSION_DENIED) {
            return ApiResult.success(null);
        }
        return ApiResult.failure(
                ApiResult.Outcome.SERVER_ERROR,
                serverResult.httpStatus(),
                CODE_LOGOUT_SERVER_UNAVAILABLE,
                LOGOUT_SERVER_UNAVAILABLE_MESSAGE,
                null,
                null);
    }

    private ApiResult<AuthSession> refreshWithSession(AuthSession stored) {
        ApiResult<TokenPair> refreshed = authApi.refresh(stored.refreshToken());
        if (!refreshed.isSuccess()) {
            return handleRefreshFailure(refreshed);
        }
        AuthSession updated = stored.withTokens(refreshed.value());
        if (!saveSession(updated)) {
            return storageFailure();
        }
        return ApiResult.success(updated);
    }

    private ApiResult<AuthSession> refreshIfNeeded(String failedAccessToken) {
        synchronized (refreshLock) {
            AuthSession stored;
            try {
                stored = tokenStore.load();
            } catch (TokenStoreException e) {
                clearStoredSessionQuietly();
                return storageFailure();
            }
            if (stored == null) {
                return authenticationFailure(CODE_NO_SESSION, "Sign in required.");
            }
            Instant now = clock.instant();
            if (stored.isRefreshExpired(now)) {
                if (!clearCredentials()) {
                    return storageFailure();
                }
                return sessionExpiredFailure();
            }
            if (!stored.accessToken().equals(failedAccessToken)) {
                // Another call already rotated the token pair; reuse it instead of a second refresh.
                return ApiResult.success(stored);
            }
            ApiResult<TokenPair> refreshed = authApi.refresh(stored.refreshToken());
            if (!refreshed.isSuccess()) {
                return handleRefreshFailure(refreshed);
            }
            AuthSession updated = stored.withTokens(refreshed.value());
            if (!saveSession(updated)) {
                return storageFailure();
            }
            return ApiResult.success(updated);
        }
    }

    private <T> ApiResult<T> handleRefreshFailure(ApiResult<?> failure) {
        if (failure.outcome() == ApiResult.Outcome.AUTHENTICATION_ERROR
                || failure.outcome() == ApiResult.Outcome.PERMISSION_DENIED) {
            if (!clearCredentials()) {
                return storageFailure();
            }
        }
        // Network and transient server failures retain credentials for retry.
        return failureFrom(failure);
    }

    private boolean saveSession(AuthSession session) {
        try {
            tokenStore.save(session);
            return true;
        } catch (TokenStoreException e) {
            // The server has already rotated the refresh token; retaining the old pair would
            // trigger reuse detection, so clear unusable local credentials.
            clearStoredSessionQuietly();
            return false;
        }
    }

    private boolean clearCredentials() {
        try {
            tokenStore.clear();
            return true;
        } catch (TokenStoreException e) {
            return false;
        }
    }

    private void clearStoredSessionQuietly() {
        try {
            tokenStore.clear();
        } catch (TokenStoreException ignored) {
            // Best-effort cleanup; the caller reports a storage failure or authentication error.
        }
    }

    private boolean clearLocalData() {
        try {
            localDataCleaner.clearUserScopedData();
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    private static <T> ApiResult<T> failureFrom(ApiResult<?> source) {
        Objects.requireNonNull(source, "source");
        if (source.outcome() == ApiResult.Outcome.SUCCESS) {
            throw new IllegalArgumentException("Success result has no failure to map");
        }
        return ApiResult.failure(
                source.outcome(),
                source.httpStatus(),
                source.code(),
                source.message(),
                source.fieldErrors(),
                source.retryAfterSeconds());
    }

    private static <T> ApiResult<T> storageFailure() {
        return ApiResult.failure(
                ApiResult.Outcome.SERVER_ERROR,
                0,
                CODE_STORAGE_ERROR,
                STORAGE_ERROR_MESSAGE,
                null,
                null);
    }

    private static <T> ApiResult<T> sessionExpiredFailure() {
        return authenticationFailure(CODE_SESSION_EXPIRED,
                "Your session has expired. Please sign in again.");
    }

    private static <T> ApiResult<T> authenticationFailure(String code, String message) {
        return ApiResult.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401, code, message, null, null);
    }
}
