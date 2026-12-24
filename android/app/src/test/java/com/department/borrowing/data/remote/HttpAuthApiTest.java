package com.department.borrowing.data.remote;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.TokenPair;
import com.department.borrowing.data.session.UserProfile;
import com.google.gson.Gson;

import org.junit.Test;

import java.io.IOException;
import java.net.SocketTimeoutException;
import java.time.Instant;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;

import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Protocol;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.ResponseBody;
import okio.Buffer;

public class HttpAuthApiTest {

    private static final String LOGIN_JSON = "{"
            + "\"access_token\":\"access-1\","
            + "\"token_type\":\"Bearer\","
            + "\"expires_at\":\"2026-12-22T10:15:00Z\","
            + "\"refresh_token\":\"refresh-1\","
            + "\"refresh_expires_at\":\"2026-12-29T10:00:00Z\","
            + "\"user\":{"
            + "\"id\":5,\"username\":\"student\",\"full_name\":\"Student One\","
            + "\"email\":\"student@example.edu\",\"role\":\"STUDENT\","
            + "\"borrower_type\":\"STUDENT\",\"is_active\":true,"
            + "\"permissions\":[\"APPROVE_REQUEST\"]}}";

    private static final class StubServer implements okhttp3.Interceptor {
        int code = 200;
        String body = "";
        String retryAfter;
        IOException failure;
        Request lastRequest;
        String lastBody;
        int calls;

        StubServer respond(int status, String responseBody) {
            this.code = status;
            this.body = responseBody;
            return this;
        }

        @Override
        public Response intercept(Chain chain) throws IOException {
            calls++;
            lastRequest = chain.request();
            lastBody = null;
            if (lastRequest.body() != null) {
                Buffer buffer = new Buffer();
                lastRequest.body().writeTo(buffer);
                lastBody = buffer.readUtf8();
            }
            if (failure != null) {
                throw failure;
            }
            Response.Builder builder = new Response.Builder()
                    .request(lastRequest)
                    .protocol(Protocol.HTTP_1_1)
                    .code(code)
                    .message("status")
                    .body(ResponseBody.create(body, MediaType.get("application/json")));
            if (retryAfter != null) {
                builder.header("Retry-After", retryAfter);
            }
            return builder.build();
        }
    }

    private static HttpAuthApi api(StubServer server) {
        OkHttpClient client = new OkHttpClient.Builder()
                .addInterceptor(server)
                .build();
        ApiClient apiClient = new ApiClient("https://api.example.edu/", client, new Gson());
        return new HttpAuthApi(apiClient);
    }

    @Test
    public void loginPostsCredentialsAndParsesSession() {
        StubServer server = new StubServer().respond(200, LOGIN_JSON);
        ApiResult<AuthSession> result = api(server).login("student", "secret-pass");

        assertTrue(result.isSuccess());
        assertEquals("POST", server.lastRequest.method());
        assertEquals("https://api.example.edu/api/v1/auth/login/",
                server.lastRequest.url().toString());
        assertNull(server.lastRequest.header("Authorization"));
        assertTrue(server.lastBody.contains("\"username\":\"student\""));
        assertTrue(server.lastBody.contains("\"password\":\"secret-pass\""));

        AuthSession session = result.value();
        assertEquals("access-1", session.accessToken());
        assertEquals("refresh-1", session.refreshToken());
        assertEquals(Instant.parse("2026-12-22T10:15:00Z"), session.accessExpiresAt());
        assertEquals(Instant.parse("2026-12-29T10:00:00Z"), session.refreshExpiresAt());
        UserProfile user = session.user();
        assertEquals(5L, user.id());
        assertEquals("student", user.username());
        assertEquals("Student One", user.fullName());
        assertEquals("student@example.edu", user.email());
        assertEquals("STUDENT", user.role());
        assertEquals("STUDENT", user.borrowerType());
        assertTrue(user.isActive());
        assertEquals(List.of("APPROVE_REQUEST"), user.permissions());
    }

    @Test
    public void mapsValidationErrorEnvelopeWithFieldErrors() {
        StubServer server = new StubServer().respond(400, "{"
                + "\"error\":{\"code\":\"VALIDATION_ERROR\",\"message\":\"Request validation failed.\","
                + "\"details\":["
                + "{\"field\":\"username\",\"code\":\"required\",\"message\":\"Username is required.\"},"
                + "{\"field\":\"password\",\"code\":\"required\",\"message\":\"Password is required.\"}],"
                + "\"request_id\":\"req-1\"}}");
        ApiResult<AuthSession> result = api(server).login("", "");

        assertEquals(ApiResult.Outcome.VALIDATION_ERROR, result.outcome());
        assertEquals(400, result.httpStatus());
        assertEquals("VALIDATION_ERROR", result.code());
        assertEquals("Request validation failed.", result.message());
        assertEquals(2, result.fieldErrors().size());
        assertEquals("username", result.fieldErrors().get(0).field());
        assertEquals("Password is required.", result.fieldErrors().get(1).message());
    }

    @Test
    public void mapsAuthenticationPermissionNotFoundConflictAndRateLimit() {
        StubServer server = new StubServer();
        HttpAuthApi api = api(server);

        server.respond(401, "{\"error\":{\"code\":\"INVALID_CREDENTIALS\","
                + "\"message\":\"Invalid username or password.\",\"details\":[]}}");
        ApiResult<AuthSession> invalid = api.login("student", "wrong");
        assertEquals(ApiResult.Outcome.AUTHENTICATION_ERROR, invalid.outcome());
        assertEquals("INVALID_CREDENTIALS", invalid.code());

        server.respond(403, "{\"error\":{\"code\":\"ADMIN_MOBILE_NOT_PERMITTED\","
                + "\"message\":\"Administrators must use the web interface.\",\"details\":[]}}");
        ApiResult<AuthSession> forbidden = api.login("admin", "pw");
        assertEquals(ApiResult.Outcome.PERMISSION_DENIED, forbidden.outcome());
        assertEquals("ADMIN_MOBILE_NOT_PERMITTED", forbidden.code());

        server.respond(404, "{\"error\":{\"code\":\"NOT_FOUND\",\"message\":\"Not found.\"}}");
        ApiResult<UserProfile> missing = api.me("token");
        assertEquals(ApiResult.Outcome.NOT_FOUND, missing.outcome());

        server.respond(409, "{\"error\":{\"code\":\"CONFLICT\",\"message\":\"Conflict.\"}}");
        ApiResult<UserProfile> conflict = api.me("token");
        assertEquals(ApiResult.Outcome.CONFLICT, conflict.outcome());

        server.retryAfter = "45";
        server.respond(429, "{\"error\":{\"code\":\"RATE_LIMITED\","
                + "\"message\":\"Too many failed attempts. Try again later.\"}}");
        ApiResult<AuthSession> limited = api.login("student", "wrong");
        assertEquals(ApiResult.Outcome.RATE_LIMITED, limited.outcome());
        assertEquals(Long.valueOf(45L), limited.retryAfterSeconds());
        assertEquals(429, limited.httpStatus());
    }

    @Test
    public void mapsServerErrorNetworkInterruptionAndMalformedSuccess() {
        StubServer server = new StubServer().respond(503,
                "{\"error\":{\"code\":\"SERVICE_UNAVAILABLE\",\"message\":\"Try later.\"}}");
        ApiResult<AuthSession> unavailable = api(server).login("student", "pw");
        assertEquals(ApiResult.Outcome.SERVER_ERROR, unavailable.outcome());
        assertEquals(503, unavailable.httpStatus());
        assertEquals("SERVICE_UNAVAILABLE", unavailable.code());

        server.failure = new IOException("connection reset");
        ApiResult<AuthSession> network = api(server).login("student", "pw");
        assertEquals(ApiResult.Outcome.NETWORK_ERROR, network.outcome());
        assertEquals("NETWORK_ERROR", network.code());
        assertEquals(0, network.httpStatus());
        assertNotNull(network.message());

        server.failure = null;
        server.respond(200, "not-json");
        ApiResult<AuthSession> malformed = api(server).login("student", "pw");
        assertEquals(ApiResult.Outcome.SERVER_ERROR, malformed.outcome());
        assertEquals("INVALID_RESPONSE", malformed.code());

        server.respond(200, "{\"access_token\":\"only\"}");
        ApiResult<TokenPair> incomplete = api(server).refresh("refresh-1");
        assertEquals(ApiResult.Outcome.SERVER_ERROR, incomplete.outcome());
        assertEquals("INVALID_RESPONSE", incomplete.code());
    }

    @Test
    public void refreshMeAndLogoutUseExpectedMethodsHeadersAndBodies() {
        StubServer server = new StubServer().respond(200,
                "{\"access_token\":\"access-2\",\"token_type\":\"Bearer\","
                        + "\"expires_at\":\"2026-12-22T10:30:00Z\","
                        + "\"refresh_token\":\"refresh-2\","
                        + "\"refresh_expires_at\":\"2026-12-29T10:30:00Z\"}");
        HttpAuthApi api = api(server);

        ApiResult<TokenPair> refreshed = api.refresh("refresh-1");
        assertTrue(refreshed.isSuccess());
        assertEquals("https://api.example.edu/api/v1/auth/refresh/",
                server.lastRequest.url().toString());
        assertTrue(server.lastBody.contains("\"refresh_token\":\"refresh-1\""));
        assertEquals("access-2", refreshed.value().accessToken());
        assertEquals("refresh-2", refreshed.value().refreshToken());
        assertEquals(Instant.parse("2026-12-22T10:30:00Z"),
                refreshed.value().accessExpiresAt());

        server.respond(200, "{\"id\":9,\"username\":\"staff\",\"full_name\":\"Staff One\","
                + "\"email\":null,\"role\":\"STAFF\",\"borrower_type\":\"DEPARTMENT_STAFF\","
                + "\"is_active\":true,\"permissions\":[\"APPROVE_REQUEST\"]}");
        ApiResult<UserProfile> me = api.me("access-2");
        assertTrue(me.isSuccess());
        assertEquals("GET", server.lastRequest.method());
        assertEquals("https://api.example.edu/api/v1/me/",
                server.lastRequest.url().toString());
        assertEquals("Bearer access-2", server.lastRequest.header("Authorization"));
        assertEquals("staff", me.value().username());
        assertNull(me.value().email());
        assertEquals("STAFF", me.value().role());

        server.respond(204, "");
        ApiResult<Void> logout = api.logout("access-2");
        assertTrue(logout.isSuccess());
        assertEquals("POST", server.lastRequest.method());
        assertEquals("https://api.example.edu/api/v1/auth/logout/",
                server.lastRequest.url().toString());
        assertEquals("Bearer access-2", server.lastRequest.header("Authorization"));
    }

    @Test
    public void socketTimeoutMapsToDistinctRetryableNetworkFailure() {
        StubServer server = new StubServer();
        server.failure = new SocketTimeoutException("read timed out");

        ApiResult<AuthSession> result = api(server).login("student", "secret-pass");

        assertFalse(result.isSuccess());
        assertEquals(ApiResult.Outcome.NETWORK_ERROR, result.outcome());
        assertEquals("NETWORK_ERROR", result.code());
        assertEquals("Unable to reach the server. Check your connection and try again.",
                result.message());
    }
}
