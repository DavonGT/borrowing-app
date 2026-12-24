package com.department.borrowing.presentation;

import androidx.lifecycle.ViewModel;

import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.remote.FieldError;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.repository.SessionRepository;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.Executor;

/** Presentation state for sign-in, startup session restore, and login errors. */
public final class LoginViewModel extends ViewModel {

    public enum Phase {
        RESTORING,
        IDLE,
        LOADING,
        SUCCESS,
        ERROR
    }

    public static final class State {
        private final Phase phase;
        private final Map<String, String> fieldErrors;
        private final String errorMessage;
        private final String errorCode;
        private final boolean retryRestore;
        private final String notice;
        private final AuthSession session;

        private State(
                Phase phase,
                Map<String, String> fieldErrors,
                String errorMessage,
                String errorCode,
                boolean retryRestore,
                String notice,
                AuthSession session) {
            this.phase = phase;
            this.fieldErrors = fieldErrors == null
                    ? Collections.emptyMap()
                    : Collections.unmodifiableMap(new LinkedHashMap<>(fieldErrors));
            this.errorMessage = errorMessage;
            this.errorCode = errorCode;
            this.retryRestore = retryRestore;
            this.notice = notice;
            this.session = session;
        }

        public Phase phase() {
            return phase;
        }

        public Map<String, String> fieldErrors() {
            return fieldErrors;
        }

        public String errorMessage() {
            return errorMessage;
        }

        public String errorCode() {
            return errorCode;
        }

        public boolean retryRestore() {
            return retryRestore;
        }

        public String notice() {
            return notice;
        }

        public AuthSession session() {
            return session;
        }
    }

    private static final State INITIAL =
            new State(Phase.RESTORING, null, null, null, false, null, null);

    private final SessionRepository repository;
    private final Executor backgroundExecutor;
    private final Executor mainExecutor;
    private final UiStateStore<State> stateStore;

    private boolean started;
    private boolean loggingIn;

    public LoginViewModel(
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

    /** Checks for a persisted session once when the screen is first created. */
    public void start() {
        if (started) {
            return;
        }
        started = true;
        restore();
    }

    public void retryRestore() {
        if (loggingIn) {
            return;
        }
        restore();
    }

    public void showNotice(String notice) {
        if (notice == null || notice.trim().isEmpty()) {
            return;
        }
        State current = stateStore.current();
        if (current.phase == Phase.IDLE || current.phase == Phase.ERROR) {
            publish(new State(
                    current.phase,
                    current.fieldErrors,
                    current.errorMessage,
                    current.errorCode,
                    current.retryRestore,
                    notice,
                    null));
        }
    }

    /** Validates input and authenticates against the backend. */
    public void login(String username, String password) {
        if (loggingIn) {
            return;
        }
        String normalizedUsername = username == null ? "" : username.trim();
        String rawPassword = password == null ? "" : password;
        Map<String, String> validation = new LinkedHashMap<>();
        if (normalizedUsername.isEmpty()) {
            validation.put("username", "Username is required.");
        }
        if (rawPassword.isEmpty()) {
            validation.put("password", "Password is required.");
        }
        if (!validation.isEmpty()) {
            publish(new State(
                    Phase.ERROR, validation, null, "VALIDATION_ERROR", false, null, null));
            return;
        }

        loggingIn = true;
        publish(new State(Phase.LOADING, null, null, null, false, null, null));
        backgroundExecutor.execute(() -> {
            ApiResult<AuthSession> result = repository.login(normalizedUsername, rawPassword);
            mainExecutor.execute(() -> {
                loggingIn = false;
                applyLoginResult(result);
            });
        });
    }

    private void restore() {
        publish(new State(Phase.RESTORING, null, null, null, false, null, null));
        backgroundExecutor.execute(() -> {
            ApiResult<AuthSession> result = repository.restoreSession();
            mainExecutor.execute(() -> applyRestoreResult(result));
        });
    }

    private void applyRestoreResult(ApiResult<AuthSession> result) {
        if (result.isSuccess()) {
            publish(new State(Phase.SUCCESS, null, null, null, false, null, result.value()));
            return;
        }
        if (result.outcome() == ApiResult.Outcome.NETWORK_ERROR) {
            publish(new State(
                    Phase.ERROR,
                    null,
                    result.message(),
                    result.code(),
                    true,
                    null,
                    null));
            return;
        }
        if (result.outcome() == ApiResult.Outcome.SERVER_ERROR) {
            publish(new State(
                    Phase.IDLE, null, null, result.code(), false, result.message(), null));
            return;
        }
        String notice = SessionRepository.CODE_NO_SESSION.equals(result.code())
                ? null
                : result.message();
        publish(new State(Phase.IDLE, null, null, result.code(), false, notice, null));
    }

    private void applyLoginResult(ApiResult<AuthSession> result) {
        if (result.isSuccess()) {
            publish(new State(Phase.SUCCESS, null, null, null, false, null, result.value()));
            return;
        }
        Map<String, String> fieldErrors = new LinkedHashMap<>();
        for (FieldError error : result.fieldErrors()) {
            String field = "username".equals(error.field()) || "password".equals(error.field())
                    ? error.field()
                    : "general";
            fieldErrors.put(field, error.message());
        }
        String message = result.message();
        if (result.outcome() == ApiResult.Outcome.RATE_LIMITED
                && result.retryAfterSeconds() != null) {
            message = message + " Try again in " + result.retryAfterSeconds() + " seconds.";
        }
        if (result.outcome() == ApiResult.Outcome.VALIDATION_ERROR && !fieldErrors.isEmpty()) {
            message = fieldErrors.containsKey("general") ? fieldErrors.remove("general") : null;
        }
        publish(new State(
                Phase.ERROR,
                fieldErrors,
                message,
                result.code(),
                false,
                null,
                null));
    }

    private void publish(State state) {
        stateStore.publish(state, mainExecutor);
    }
}
