package com.department.borrowing;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;

import com.department.borrowing.data.remote.ApiClient;
import com.department.borrowing.data.remote.HttpAuthApi;
import com.department.borrowing.data.session.KeystoreTokenStore;
import com.department.borrowing.repository.RoomLocalDataCleaner;
import com.department.borrowing.repository.SessionRepository;
import com.google.gson.Gson;

import java.time.Clock;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import okhttp3.OkHttpClient;

/** Process-wide dependency container; authentication dependencies are created lazily. */
public final class AppContainer {

    private final Context appContext;
    private final Executor backgroundExecutor;
    private final Executor mainExecutor;
    private volatile SessionRepository sessionRepository;

    public AppContainer(Context context) {
        this.appContext = context.getApplicationContext();
        this.backgroundExecutor = Executors.newSingleThreadExecutor(runnable -> {
            Thread thread = new Thread(runnable, "auth-io");
            thread.setDaemon(true);
            return thread;
        });
        Handler mainHandler = new Handler(Looper.getMainLooper());
        this.mainExecutor = mainHandler::post;
    }

    public Executor backgroundExecutor() {
        return backgroundExecutor;
    }

    public Executor mainExecutor() {
        return mainExecutor;
    }

    public SessionRepository sessionRepository() {
        SessionRepository current = sessionRepository;
        if (current == null) {
            synchronized (this) {
                current = sessionRepository;
                if (current == null) {
                    current = createSessionRepository();
                    sessionRepository = current;
                }
            }
        }
        return current;
    }

    private SessionRepository createSessionRepository() {
        OkHttpClient httpClient = new OkHttpClient.Builder()
                .connectTimeout(10, TimeUnit.SECONDS)
                .readTimeout(15, TimeUnit.SECONDS)
                .writeTimeout(15, TimeUnit.SECONDS)
                .callTimeout(30, TimeUnit.SECONDS)
                .retryOnConnectionFailure(false)
                .build();
        ApiClient apiClient = new ApiClient(BuildConfig.API_BASE_URL, httpClient, new Gson());
        return new SessionRepository(
                new HttpAuthApi(apiClient),
                new KeystoreTokenStore(appContext),
                new RoomLocalDataCleaner(appContext),
                Clock.systemUTC());
    }
}
