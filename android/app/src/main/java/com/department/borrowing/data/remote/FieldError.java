package com.department.borrowing.data.remote;

import java.util.Objects;

/** Field-level validation detail returned by the API error envelope. */
public final class FieldError {

    private final String field;
    private final String code;
    private final String message;

    public FieldError(String field, String code, String message) {
        this.field = Objects.requireNonNull(field, "field");
        this.code = code;
        this.message = message == null ? "Invalid value." : message;
    }

    public String field() {
        return field;
    }

    public String code() {
        return code;
    }

    public String message() {
        return message;
    }
}
