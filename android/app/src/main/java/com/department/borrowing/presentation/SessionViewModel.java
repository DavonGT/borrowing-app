package com.department.borrowing.presentation;

import androidx.lifecycle.ViewModel;

import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.UserProfile;
import com.department.borrowing.repository.SessionRepository;

import java.util.concurrent.Executor;

/** Presentation state for an authenticated session and sign-out. */
public final class SessionViewModel extends ViewModel {

    public enum Phase {
        LOADING,
        AUTHENTICATED,
        ERROR,
        UNAUTHENTICATED,
        SIGNING_OUT,
        SIGNED_OUT
    }

    public static final class State {
        private final Phase phase;
        private final AuthSession session;
        private final String errorMessage;
        private final boolean retryable;
        private final String notice;
        private final String warning;

        private State(
                Phase phase,
                AuthSession session,
                String errorMessage,
                boolean retryable,
                String notice,
                String warning) {
            this.phase = phase;
            this.session = session;
            this.errorMessage = errorMessage;
            this.retryable = retryable;
            this.notice = notice;
            this.warning = warning;
        }

        public Phase phase() {
            return phase;
        }

        public AuthSession session() {
            return session;
        }

        public String errorMessage() {
            return errorMessage;
        }

        public boolean retryable() {
            return retryable;
        }

        public String notice() {
            return notice;
        }

        public String warning() {
            return warning;
        }
    }

    private static final State INITIAL =
            new State(Phase.LOADING, null, null, false, null, null);

    private final SessionRepository repository;
    private final Executor backgroundExecutor;
    private final Executor mainExecutor;
    private final UiStateStore<State> stateStore;

    private boolean started;
    private boolean signingOut;

    public SessionViewModel(
            SessionRepository repository,
            Executor backgroundExecutor,
            Executor mainExecutor) {
        this.repository = repository;
        this.backgroundExecutor = backgroundExecutor;
        this.mainExecutor = mainExecutor;
        this.stateStore = new UiStateStore<>(INITIAL);
    }

    public UiStateStore<State> states() {
        return stateStore;
    }

    public void start() {
        if (started) {
            return;
        }
        started = true;
        load();
    }

    public void retry() {
        if (signingOut) {
            return;
        }
        load();
    }

    public void logout() {
        if (signingOut) {
            return;
        }
        signingOut = true;
        State current = stateStore.current();
        publish(new State(Phase.SIGNING_OUT, current.session, null, false, null, null));
        backgroundExecutor.execute(() -> {
            ApiResult<Void> result = repository.logout();
            mainExecutor.execute(() -> {
                signingOut = false;
                String warning = result.isSuccess() ? null : result.message();
                publish(new State(Phase.SIGNED_OUT, null, null, false, null, warning));
            });
        });
    }

    private void load() {
        publish(new State(Phase.LOADING, null, null, false, null, null));
        backgroundExecutor.execute(() -> {
            ApiResult<AuthSession> restored = repository.restoreSession();
            if (!restored.isSuccess()) {
                mainExecutor.execute(() -> applyRestoreFailure(restored));
                return;
            }
            ApiResult<UserProfile> profile = repository.getCurrentUser();
            mainExecutor.execute(() -> applyProfileResult(restored.value(), profile));
        });
    }

    private void applyRestoreFailure(ApiResult<AuthSession> result) {
        if (result.outcome() == ApiResult.Outcome.NETWORK_ERROR
                || result.outcome() == ApiResult.Outcome.SERVER_ERROR) {
            publish(new State(
                    Phase.ERROR,
                    null,
                    result.message(),
                    true,
                    null,
                    null));
            return;
        }
        publish(new State(Phase.UNAUTHENTICATED, null, result.message(), false, null, null));
    }

    private void applyProfileResult(
            AuthSession restored, ApiResult<UserProfile> profileResult) {
        if (profileResult.isSuccess()) {
            AuthSession updated = restored.withUser(profileResult.value());
            publish(new State(Phase.AUTHENTICATED, updated, null, false, null, null));
            return;
        }
        if (profileResult.outcome() == ApiResult.Outcome.AUTHENTICATION_ERROR) {
            publish(new State(
                    Phase.UNAUTHENTICATED,
                    null,
                    profileResult.message(),
                    false,
                    null,
                    null));
            return;
        }
        String notice = profileResult.outcome() == ApiResult.Outcome.NETWORK_ERROR
                ? "Offline: showing saved account details."
                : profileResult.message();
        publish(new State(Phase.AUTHENTICATED, restored, null, false, notice, null));
    }

    private void publish(State state) {
        stateStore.publish(state, mainExecutor);
    }
}
