package com.department.borrowing.data.session;

/** Secure persistent storage for the authenticated session. */
public interface TokenStore {

    /** Returns the stored session, or {@code null} when no session is stored. */
    AuthSession load() throws TokenStoreException;

    /** Atomically replaces the stored session. */
    void save(AuthSession session) throws TokenStoreException;

    /** Removes stored credentials and any wrapping key material. */
    void clear() throws TokenStoreException;
}
