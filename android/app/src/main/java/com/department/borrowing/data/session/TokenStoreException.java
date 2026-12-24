package com.department.borrowing.data.session;

/** Raised when persisted authentication credentials cannot be read or written safely. */
public final class TokenStoreException extends Exception {

    public TokenStoreException(String message) {
        super(message);
    }

    public TokenStoreException(String message, Throwable cause) {
        super(message, cause);
    }
}
