package com.department.borrowing.data.remote;

import com.google.gson.Gson;

import java.util.Objects;

import okhttp3.HttpUrl;
import okhttp3.OkHttpClient;
import okhttp3.Request;

/**
 * HTTPS transport foundation for the versioned mobile API.
 *
 * <p>The base URL comes from build configuration (Gradle property
 * {@code borrowingApiBaseUrl} or environment variable {@code BORROWING_API_BASE_URL}),
 * never from a committed environment-specific constant. Endpoint methods are added by
 * milestone API tasks.</p>
 */
public final class ApiClient {

    private final HttpUrl baseUrl;
    private final OkHttpClient httpClient;
    private final Gson gson;

    public ApiClient(String baseUrl, OkHttpClient httpClient, Gson gson) {
        this.baseUrl = parseHttpsBaseUrl(baseUrl);
        this.httpClient = Objects.requireNonNull(httpClient, "httpClient");
        this.gson = Objects.requireNonNull(gson, "gson");
    }

    public HttpUrl baseUrl() {
        return baseUrl;
    }

    public OkHttpClient httpClient() {
        return httpClient;
    }

    public Gson gson() {
        return gson;
    }

    /**
     * Builds a request for a path relative to the configured API base (for example
     * {@code "auth/login/"}). Absolute or scheme-relative paths are rejected.
     */
    public Request.Builder requestBuilder(String relativePath) {
        if (relativePath == null || relativePath.isEmpty()
                || relativePath.startsWith("/")
                || relativePath.contains("://")) {
            throw new IllegalArgumentException("Relative API path required");
        }
        HttpUrl resolved = baseUrl.resolve(relativePath);
        if (resolved == null) {
            throw new IllegalArgumentException("Invalid relative API path");
        }
        return new Request.Builder().url(resolved);
    }

    private static HttpUrl parseHttpsBaseUrl(String rawBaseUrl) {
        if (rawBaseUrl == null || rawBaseUrl.trim().isEmpty()) {
            throw new IllegalArgumentException(
                    "API base URL is not configured; set borrowingApiBaseUrl or BORROWING_API_BASE_URL");
        }
        HttpUrl parsed = HttpUrl.get(rawBaseUrl.trim());
        if (!"https".equalsIgnoreCase(parsed.scheme())) {
            throw new IllegalArgumentException("API base URL must use HTTPS");
        }
        if (parsed.host().isEmpty()) {
            throw new IllegalArgumentException("API base URL must include a host");
        }
        return parsed.newBuilder().encodedPath(
                parsed.encodedPath().endsWith("/") ? parsed.encodedPath() : parsed.encodedPath() + "/"
        ).build();
    }
}
