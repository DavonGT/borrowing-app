package com.department.borrowing.data.session;

import java.time.Instant;
import java.util.Objects;

/** Access and refresh credential pair issued by the backend. */
public final class TokenPair {

    private final String accessToken;
    private final String refreshToken;
    private final Instant accessExpiresAt;
    private final Instant refreshExpiresAt;

    public TokenPair(
            String accessToken,
            String refreshToken,
            Instant accessExpiresAt,
            Instant refreshExpiresAt) {
        this.accessToken = Objects.requireNonNull(accessToken, "accessToken");
        this.refreshToken = Objects.requireNonNull(refreshToken, "refreshToken");
        this.accessExpiresAt = Objects.requireNonNull(accessExpiresAt, "accessExpiresAt");
        this.refreshExpiresAt = Objects.requireNonNull(refreshExpiresAt, "refreshExpiresAt");
    }

    public String accessToken() {
        return accessToken;
    }

    public String refreshToken() {
        return refreshToken;
    }

    public Instant accessExpiresAt() {
        return accessExpiresAt;
    }

    public Instant refreshExpiresAt() {
        return refreshExpiresAt;
    }
}
