package com.department.borrowing.data.session;

import java.time.Instant;
import java.util.Objects;

/** Complete authenticated session persisted in secure storage. */
public final class AuthSession {

    private final TokenPair tokens;
    private final UserProfile user;

    public AuthSession(TokenPair tokens, UserProfile user) {
        this.tokens = Objects.requireNonNull(tokens, "tokens");
        this.user = Objects.requireNonNull(user, "user");
    }

    public TokenPair tokens() {
        return tokens;
    }

    public UserProfile user() {
        return user;
    }

    public String accessToken() {
        return tokens.accessToken();
    }

    public String refreshToken() {
        return tokens.refreshToken();
    }

    public Instant accessExpiresAt() {
        return tokens.accessExpiresAt();
    }

    public Instant refreshExpiresAt() {
        return tokens.refreshExpiresAt();
    }

    public boolean isAccessExpired(Instant now) {
        return !tokens.accessExpiresAt().isAfter(now);
    }

    public boolean isRefreshExpired(Instant now) {
        return !tokens.refreshExpiresAt().isAfter(now);
    }

    public AuthSession withTokens(TokenPair replacement) {
        return new AuthSession(replacement, user);
    }

    public AuthSession withUser(UserProfile profile) {
        return new AuthSession(tokens, profile);
    }
}
