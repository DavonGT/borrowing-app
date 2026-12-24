package com.department.borrowing;

import android.app.Application;

/** Application entry point owning process-wide dependencies. */
public class BorrowingApplication extends Application {

    private AppContainer container;

    @Override
    public void onCreate() {
        super.onCreate();
        container = new AppContainer(this);
    }

    public AppContainer container() {
        return container;
    }
}
