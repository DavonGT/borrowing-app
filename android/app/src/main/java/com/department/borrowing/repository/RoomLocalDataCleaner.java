package com.department.borrowing.repository;

import android.content.Context;

import com.department.borrowing.data.local.AppDatabase;

import java.util.Objects;

/** Clears user-scoped Room tables; call from a background thread. */
public final class RoomLocalDataCleaner implements LocalDataCleaner {

    private final Context appContext;

    public RoomLocalDataCleaner(Context context) {
        this.appContext = Objects.requireNonNull(context, "context").getApplicationContext();
    }

    @Override
    public void clearUserScopedData() {
        AppDatabase.getInstance(appContext).clearUserScopedData();
    }
}
