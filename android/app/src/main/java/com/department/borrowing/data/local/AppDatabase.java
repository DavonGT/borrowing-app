package com.department.borrowing.data.local;

import android.content.Context;

import androidx.room.Database;
import androidx.room.Room;
import androidx.room.RoomDatabase;

/**
 * Room database foundation. Approved cache and pending-queue entities are added by the
 * offline milestone using the approved {@code OFFLINE_SYNC.md} schema.
 */
@Database(entities = {PendingOperationEntity.class}, version = 1, exportSchema = true)
public abstract class AppDatabase extends RoomDatabase {

    private static final String DATABASE_NAME = "borrowing.db";

    private static volatile AppDatabase instance;

    public static AppDatabase getInstance(Context context) {
        if (instance == null) {
            synchronized (AppDatabase.class) {
                if (instance == null) {
                    instance = Room.databaseBuilder(
                                    context.getApplicationContext(),
                                    AppDatabase.class,
                                    DATABASE_NAME)
                            .build();
                }
            }
        }
        return instance;
    }

    /** Removes all user-scoped cached and queued rows; must be called off the main thread. */
    public void clearUserScopedData() {
        clearAllTables();
    }
}
