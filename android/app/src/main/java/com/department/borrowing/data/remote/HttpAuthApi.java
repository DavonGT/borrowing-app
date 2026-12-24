package com.department.borrowing.data.remote;

import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.TokenPair;
import com.department.borrowing.data.session.UserProfile;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParseException;
import com.google.gson.JsonParser;

import java.io.IOException;
import java.time.Instant;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Objects;

import okhttp3.MediaType;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import okhttp3.ResponseBody;

/** OkHttp implementation of the authentication API with consistent error mapping. */
public final class HttpAuthApi implements AuthApi {

    private static final MediaType JSON = MediaType.get("application/json; charset=utf-8");
    private static final String LOGIN_PATH = "api/v1/auth/login/";
    private static final String REFRESH_PATH = "api/v1/auth/refresh/";
    private static final String LOGOUT_PATH = "api/v1/auth/logout/";
    private static final String ME_PATH = "api/v1/me/";
    private static final String GENERIC_ERROR = "Something went wrong. Please try again.";

    private final ApiClient apiClient;

    public HttpAuthApi(ApiClient apiClient) {
        this.apiClient = Objects.requireNonNull(apiClient, "apiClient");
    }

    @Override
    public ApiResult<AuthSession> login(String username, String password) {
        JsonObject payload = new JsonObject();
        payload.addProperty("username", username);
        payload.addProperty("password", password);
        Request request = apiClient.requestBuilder(LOGIN_PATH)
                .post(RequestBody.create(payload.toString(), JSON))
                .build();
        return execute(request, body -> parseLogin(body.toString()));
    }

    @Override
    public ApiResult<TokenPair> refresh(String refreshToken) {
        JsonObject payload = new JsonObject();
        payload.addProperty("refresh_token", refreshToken);
        Request request = apiClient.requestBuilder(REFRESH_PATH)
                .post(RequestBody.create(payload.toString(), JSON))
                .build();
        return execute(request, body -> parseTokenPair(body.toString()));
    }

    @Override
    public ApiResult<UserProfile> me(String accessToken) {
        Request request = apiClient.requestBuilder(ME_PATH)
                .header("Authorization", "Bearer " + accessToken)
                .get()
                .build();
        return execute(request, body -> parseUser(body.toString()));
    }

    @Override
    public ApiResult<Void> logout(String accessToken) {
        Request request = apiClient.requestBuilder(LOGOUT_PATH)
                .header("Authorization", "Bearer " + accessToken)
                .post(RequestBody.create("", null))
                .build();
        return execute(request, body -> null);
    }

    private interface BodyParser<T> {
        T parse(String body) throws InvalidResponseException;
    }

    private <T> ApiResult<T> execute(Request request, BodyParser<T> parser) {
        try (Response response = apiClient.httpClient().newCall(request).execute()) {
            int status = response.code();
            String bodyText = readBody(response.body());
            if (response.isSuccessful()) {
                try {
                    T value = parser.parse(bodyText);
                    return ApiResult.success(status, value);
                } catch (InvalidResponseException | JsonParseException
                        | DateTimeParseException | IllegalStateException e) {
                    return ApiResult.failure(
                            ApiResult.Outcome.SERVER_ERROR,
                            status,
                            "INVALID_RESPONSE",
                            "The server returned an unexpected response.",
                            null,
                            null);
                }
            }
            return mapError(status, bodyText, response.header("Retry-After"));
        } catch (IOException e) {
            return ApiResult.failure(
                    ApiResult.Outcome.NETWORK_ERROR,
                    0,
                    "NETWORK_ERROR",
                    "Unable to reach the server. Check your connection and try again.",
                    null,
                    null);
        }
    }

    private static String readBody(ResponseBody body) throws IOException {
        if (body == null) {
            return "";
        }
        return body.string();
    }

    private static <T> ApiResult<T> mapError(
            int status, String bodyText, String retryAfterHeader) {
        JsonObject error = parseErrorObject(bodyText);
        String code = getString(error, "code");
        String message = getString(error, "message");
        List<FieldError> fieldErrors = parseFieldErrors(
                error == null ? null : error.get("details"));
        if (code == null) {
            code = "HTTP_" + status;
        }
        if (message == null || message.trim().isEmpty()) {
            message = defaultMessageFor(status);
        }
        ApiResult.Outcome outcome;
        switch (status) {
            case 400:
                outcome = ApiResult.Outcome.VALIDATION_ERROR;
                break;
            case 401:
                outcome = ApiResult.Outcome.AUTHENTICATION_ERROR;
                break;
            case 403:
                outcome = ApiResult.Outcome.PERMISSION_DENIED;
                break;
            case 404:
                outcome = ApiResult.Outcome.NOT_FOUND;
                break;
            case 409:
                outcome = ApiResult.Outcome.CONFLICT;
                break;
            case 429:
                outcome = ApiResult.Outcome.RATE_LIMITED;
                break;
            default:
                outcome = ApiResult.Outcome.SERVER_ERROR;
                break;
        }
        Long retryAfter = null;
        if (status == 429) {
            retryAfter = parseRetryAfter(retryAfterHeader);
        }
        return ApiResult.failure(outcome, status, code, message, fieldErrors, retryAfter);
    }

    private static JsonObject parseErrorObject(String bodyText) {
        if (bodyText == null || bodyText.trim().isEmpty()) {
            return null;
        }
        try {
            JsonElement root = JsonParser.parseString(bodyText);
            if (!root.isJsonObject()) {
                return null;
            }
            JsonElement error = root.getAsJsonObject().get("error");
            return error != null && error.isJsonObject() ? error.getAsJsonObject() : null;
        } catch (JsonParseException | IllegalStateException e) {
            return null;
        }
    }

    private static String getString(JsonObject object, String key) {
        if (object == null || !object.has(key) || object.get(key).isJsonNull()) {
            return null;
        }
        JsonElement element = object.get(key);
        return element.isJsonPrimitive() ? element.getAsString() : null;
    }

    private static List<FieldError> parseFieldErrors(JsonElement details) {
        if (details == null || !details.isJsonArray()) {
            return Collections.emptyList();
        }
        JsonArray array = details.getAsJsonArray();
        List<FieldError> errors = new ArrayList<>();
        for (JsonElement element : array) {
            if (!element.isJsonObject()) {
                continue;
            }
            JsonObject detail = element.getAsJsonObject();
            String field = getString(detail, "field");
            if (field == null || field.trim().isEmpty()) {
                continue;
            }
            errors.add(new FieldError(
                    field, getString(detail, "code"), getString(detail, "message")));
        }
        return errors;
    }

    private static Long parseRetryAfter(String header) {
        if (header == null || header.trim().isEmpty()) {
            return null;
        }
        try {
            long seconds = Long.parseLong(header.trim());
            return seconds > 0 ? seconds : null;
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static String defaultMessageFor(int status) {
        if (status >= 500) {
            return "The server is unavailable right now. Please try again.";
        }
        return GENERIC_ERROR;
    }

    private static AuthSession parseLogin(String json) throws InvalidResponseException {
        JsonObject root = parseObject(json);
        TokenPair tokens = parseTokenPair(root);
        UserProfile user = parseUser(root.get("user"));
        return new AuthSession(tokens, user);
    }

    private static TokenPair parseTokenPair(String json) throws InvalidResponseException {
        return parseTokenPair(parseObject(json));
    }

    private static TokenPair parseTokenPair(JsonObject root) throws InvalidResponseException {
        String accessToken = requiredString(root, "access_token");
        String refreshToken = requiredString(root, "refresh_token");
        Instant accessExpiresAt = parseInstant(requiredString(root, "expires_at"));
        Instant refreshExpiresAt = parseInstant(requiredString(root, "refresh_expires_at"));
        return new TokenPair(accessToken, refreshToken, accessExpiresAt, refreshExpiresAt);
    }

    private static UserProfile parseUser(String json) throws InvalidResponseException {
        return parseUser(JsonParser.parseString(json));
    }

    private static UserProfile parseUser(JsonElement userElement) throws InvalidResponseException {
        if (userElement == null || !userElement.isJsonObject()) {
            throw new InvalidResponseException();
        }
        JsonObject user = userElement.getAsJsonObject();
        long id = requiredLong(user, "id");
        String username = requiredString(user, "username");
        String fullName = requiredString(user, "full_name");
        String email = getString(user, "email");
        String role = requiredString(user, "role");
        String borrowerType = getString(user, "borrower_type");
        boolean active = requiredBoolean(user, "is_active");
        List<String> permissions = parseStringList(user.get("permissions"));
        return new UserProfile(
                id, username, fullName, email, role, borrowerType, active, permissions);
    }

    private static JsonObject parseObject(String json) throws InvalidResponseException {
        if (json == null) {
            throw new InvalidResponseException();
        }
        JsonElement root = JsonParser.parseString(json);
        if (!root.isJsonObject()) {
            throw new InvalidResponseException();
        }
        return root.getAsJsonObject();
    }

    private static String requiredString(JsonObject object, String key)
            throws InvalidResponseException {
        String value = getString(object, key);
        if (value == null || value.trim().isEmpty()) {
            throw new InvalidResponseException();
        }
        return value;
    }

    private static long requiredLong(JsonObject object, String key)
            throws InvalidResponseException {
        if (object == null || !object.has(key) || object.get(key).isJsonNull()) {
            throw new InvalidResponseException();
        }
        try {
            return object.get(key).getAsLong();
        } catch (RuntimeException e) {
            throw new InvalidResponseException();
        }
    }

    private static boolean requiredBoolean(JsonObject object, String key)
            throws InvalidResponseException {
        if (object == null || !object.has(key) || object.get(key).isJsonNull()) {
            throw new InvalidResponseException();
        }
        try {
            return object.get(key).getAsBoolean();
        } catch (RuntimeException e) {
            throw new InvalidResponseException();
        }
    }

    private static List<String> parseStringList(JsonElement element) {
        if (element == null || !element.isJsonArray()) {
            return Collections.emptyList();
        }
        List<String> values = new ArrayList<>();
        for (JsonElement item : element.getAsJsonArray()) {
            if (item.isJsonPrimitive()) {
                values.add(item.getAsString());
            }
        }
        return values;
    }

    private static Instant parseInstant(String raw) throws DateTimeParseException {
        return Instant.parse(raw.trim());
    }

    private static final class InvalidResponseException extends Exception {
        InvalidResponseException() {
            super("Invalid API response");
        }
    }
}
