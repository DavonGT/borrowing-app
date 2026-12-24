package com.department.borrowing.data.remote;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** Outcome of a backend API call, including mapped failures. */
public final class ApiResult<T> {

    public enum Outcome {
        SUCCESS,
        VALIDATION_ERROR,
        AUTHENTICATION_ERROR,
        PERMISSION_DENIED,
        NOT_FOUND,
        CONFLICT,
        RATE_LIMITED,
        SERVER_ERROR,
        NETWORK_ERROR
    }

    private final Outcome outcome;
    private final T value;
    private final int httpStatus;
    private final String code;
    private final String message;
    private final List<FieldError> fieldErrors;
    private final Long retryAfterSeconds;

    private ApiResult(
            Outcome outcome,
            T value,
            int httpStatus,
            String code,
            String message,
            List<FieldError> fieldErrors,
            Long retryAfterSeconds) {
        this.outcome = outcome;
        this.value = value;
        this.httpStatus = httpStatus;
        this.code = code;
        this.message = message;
        this.fieldErrors = fieldErrors == null
                ? Collections.emptyList()
                : Collections.unmodifiableList(new ArrayList<>(fieldErrors));
        this.retryAfterSeconds = retryAfterSeconds;
    }

    public static <T> ApiResult<T> success(T value) {
        return new ApiResult<>(Outcome.SUCCESS, value, 200, null, null, null, null);
    }

    public static <T> ApiResult<T> success(int httpStatus, T value) {
        return new ApiResult<>(Outcome.SUCCESS, value, httpStatus, null, null, null, null);
    }

    public static <T> ApiResult<T> failure(
            Outcome outcome,
            int httpStatus,
            String code,
            String message,
            List<FieldError> fieldErrors,
            Long retryAfterSeconds) {
        return new ApiResult<>(
                outcome, null, httpStatus, code, message, fieldErrors, retryAfterSeconds);
    }

    public Outcome outcome() {
        return outcome;
    }

    public boolean isSuccess() {
        return outcome == Outcome.SUCCESS;
    }

    public T value() {
        return value;
    }

    public int httpStatus() {
        return httpStatus;
    }

    public String code() {
        return code;
    }

    public String message() {
        return message;
    }

    public List<FieldError> fieldErrors() {
        return fieldErrors;
    }

    public Long retryAfterSeconds() {
        return retryAfterSeconds;
    }
}
