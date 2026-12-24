package com.department.borrowing.repository;

/** Removes user-scoped cached data and queued operations from local storage. */
public interface LocalDataCleaner {

    void clearUserScopedData() throws Exception;
}
