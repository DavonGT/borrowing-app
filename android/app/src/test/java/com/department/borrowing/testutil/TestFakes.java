package com.department.borrowing.testutil;

import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.remote.AuthApi;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.TokenPair;
import com.department.borrowing.data.session.TokenStore;
import com.department.borrowing.data.session.TokenStoreException;
import com.department.borrowing.data.session.UserProfile;
import com.department.borrowing.repository.LocalDataCleaner;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Shared JVM test doubles; no Android classes are referenced. */
public final class TestFakes {

    private TestFakes() {
    }

    public static final class MutableClock extends Clock {
        private Instant now;

        public MutableClock(Instant now) {
            this.now = now;
        }

        public void set(Instant instant) {
            this.now = instant;
        }

        @Override
        public ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override
        public Clock withZone(ZoneId zone) {
            return this;
        }

        @Override
        public Instant instant() {
            return now;
        }
    }

    public static final class FakeTokenStore implements TokenStore {
        public AuthSession session;
        public boolean failLoad;
        public boolean failSave;
        public boolean failClear;
        public int loadCount;
        public int saveCount;
        public int clearCount;

        public FakeTokenStore() {
        }

        public FakeTokenStore(AuthSession session) {
            this.session = session;
        }

        @Override
        public AuthSession load() throws TokenStoreException {
            loadCount++;
            if (failLoad) {
                throw new TokenStoreException("load failed");
            }
            return session;
        }

        @Override
        public void save(AuthSession newSession) throws TokenStoreException {
            saveCount++;
            if (failSave) {
                throw new TokenStoreException("save failed");
            }
            this.session = newSession;
        }

        @Override
        public void clear() throws TokenStoreException {
            clearCount++;
            if (failClear) {
                throw new TokenStoreException("clear failed");
            }
            this.session = null;
        }
    }

    public static final class RecordingCleaner implements LocalDataCleaner {
        public int calls;
        public boolean fail;

        @Override
        public void clearUserScopedData() throws Exception {
            calls++;
            if (fail) {
                throw new Exception("cleanup failed");
            }
        }
    }

    public static final class FakeAuthApi implements AuthApi {
        public ApiResult<AuthSession> loginResult;
        public ApiResult<TokenPair> refreshResult;
        public ApiResult<UserProfile> meResult;
        public ApiResult<Void> logoutResult;

        public int loginCalls;
        public int refreshCalls;
        public int meCalls;
        public int logoutCalls;
        public String lastUsername;
        public String lastPassword;
        public String lastRefreshToken;
        public final List<String> meTokens = new ArrayList<>();
        public final List<String> logoutTokens = new ArrayList<>();
        public MeBehavior meBehavior;

        public interface MeBehavior {
            ApiResult<UserProfile> respond(String accessToken, int callNumber);
        }

        @Override
        public ApiResult<AuthSession> login(String username, String password) {
            loginCalls++;
            lastUsername = username;
            lastPassword = password;
            return loginResult;
        }

        @Override
        public ApiResult<TokenPair> refresh(String refreshToken) {
            refreshCalls++;
            lastRefreshToken = refreshToken;
            return refreshResult;
        }

        @Override
        public ApiResult<UserProfile> me(String accessToken) {
            meCalls++;
            meTokens.add(accessToken);
            if (meBehavior != null) {
                return meBehavior.respond(accessToken, meCalls);
            }
            return meResult;
        }

        @Override
        public ApiResult<Void> logout(String accessToken) {
            logoutCalls++;
            logoutTokens.add(accessToken);
            return logoutResult;
        }
    }

    public static UserProfile profile(String role, String... permissions) {
        return new UserProfile(
                7L,
                "student",
                "Student One",
                "student@example.edu",
                role,
                "STUDENT",
                true,
                Arrays.asList(permissions));
    }

    public static AuthSession session(
            String accessToken,
            String refreshToken,
            Instant accessExpiresAt,
            Instant refreshExpiresAt,
            UserProfile user) {
        return new AuthSession(
                new TokenPair(accessToken, refreshToken, accessExpiresAt, refreshExpiresAt),
                user);
    }

    public static ApiResult<TokenPair> tokenPair(String access, String refresh,
                                                 Instant accessExpiry, Instant refreshExpiry) {
        return ApiResult.success(new TokenPair(access, refresh, accessExpiry, refreshExpiry));
    }

    public static <T> ApiResult<T> failure(
            ApiResult.Outcome outcome, int status, String code, String message) {
        return ApiResult.failure(outcome, status, code, message, null, null);
    }
}
