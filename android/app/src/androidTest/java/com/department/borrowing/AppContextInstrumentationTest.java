package com.department.borrowing;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import android.content.Context;
import android.database.Cursor;

import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;

import com.department.borrowing.data.local.AppDatabase;

import org.junit.Test;
import org.junit.runner.RunWith;

@RunWith(AndroidJUnit4.class)
public class AppContextInstrumentationTest {

    @Test
    public void targetContextUsesApplicationId() {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        assertEquals("com.department.borrowing.debug", context.getPackageName());
    }

    @Test
    public void roomDatabaseInitializesApprovedSchema() {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        AppDatabase database = AppDatabase.getInstance(context);
        try {
            try (Cursor cursor = database.getOpenHelper().getReadableDatabase().query(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'pending_operation'")) {
                assertTrue(cursor.moveToFirst());
            }
        } finally {
            database.close();
        }
    }
}
