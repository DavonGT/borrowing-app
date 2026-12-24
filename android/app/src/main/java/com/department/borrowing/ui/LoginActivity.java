package com.department.borrowing.ui;

import android.content.Intent;
import android.os.Bundle;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;

import androidx.annotation.NonNull;
import androidx.appcompat.app.AppCompatActivity;
import androidx.lifecycle.ViewModel;
import androidx.lifecycle.ViewModelProvider;

import com.department.borrowing.AppContainer;
import com.department.borrowing.BorrowingApplication;
import com.department.borrowing.R;
import com.department.borrowing.presentation.LoginViewModel;
import com.department.borrowing.repository.SessionRepository;
import com.google.android.material.button.MaterialButton;
import com.google.android.material.progressindicator.CircularProgressIndicator;
import com.google.android.material.textfield.TextInputEditText;
import com.google.android.material.textfield.TextInputLayout;

import java.util.Map;

/** Sign-in screen and authentication entry point. */
public final class LoginActivity extends AppCompatActivity {

    public static final String EXTRA_NOTICE = "com.department.borrowing.extra.NOTICE";

    private LoginViewModel viewModel;
    private UiStateStoreListener listener;
    private TextInputLayout usernameLayout;
    private TextInputLayout passwordLayout;
    private TextInputEditText usernameInput;
    private TextInputEditText passwordInput;
    private MaterialButton loginButton;
    private MaterialButton retryButton;
    private CircularProgressIndicator progress;
    private TextView noticeView;
    private TextView errorView;
    private boolean navigated;
    private String pendingIntentNotice;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        setContentView(R.layout.activity_login);
        bindViews();
        pendingIntentNotice = getIntent() == null
                ? null
                : getIntent().getStringExtra(EXTRA_NOTICE);

        try {
            AppContainer container = ((BorrowingApplication) getApplication()).container();
            SessionRepository repository = container.sessionRepository();
            LoginViewModelFactory factory = new LoginViewModelFactory(
                    repository, container.backgroundExecutor(), container.mainExecutor());
            viewModel = new ViewModelProvider(this, factory).get(LoginViewModel.class);
        } catch (RuntimeException e) {
            showConfigurationError();
            return;
        }

        listener = new UiStateStoreListener();
        viewModel.states().addListener(listener);

        loginButton.setOnClickListener(view -> submitLogin());
        retryButton.setOnClickListener(view -> viewModel.retryRestore());
        viewModel.start();
    }

    @Override
    protected void onDestroy() {
        if (viewModel != null && listener != null) {
            viewModel.states().removeListener(listener);
        }
        super.onDestroy();
    }

    private void bindViews() {
        usernameLayout = findViewById(R.id.username_layout);
        passwordLayout = findViewById(R.id.password_layout);
        usernameInput = findViewById(R.id.username_input);
        passwordInput = findViewById(R.id.password_input);
        loginButton = findViewById(R.id.login_button);
        retryButton = findViewById(R.id.retry_button);
        progress = findViewById(R.id.login_progress);
        noticeView = findViewById(R.id.login_notice);
        errorView = findViewById(R.id.login_error);
    }

    private void submitLogin() {
        if (viewModel == null) {
            return;
        }
        CharSequence username = usernameInput.getText();
        CharSequence password = passwordInput.getText();
        viewModel.login(
                username == null ? "" : username.toString(),
                password == null ? "" : password.toString());
    }

    private void showConfigurationError() {
        loginButton.setEnabled(false);
        usernameInput.setEnabled(false);
        passwordInput.setEnabled(false);
        errorView.setText(R.string.configuration_error);
        errorView.setVisibility(View.VISIBLE);
    }

    private void render(LoginViewModel.State state) {
        if (pendingIntentNotice != null
                && (state.phase() == LoginViewModel.Phase.IDLE
                        || state.phase() == LoginViewModel.Phase.ERROR)) {
            String notice = pendingIntentNotice;
            pendingIntentNotice = null;
            viewModel.showNotice(notice);
            return;
        }

        boolean busy = state.phase() == LoginViewModel.Phase.RESTORING
                || state.phase() == LoginViewModel.Phase.LOADING
                || state.phase() == LoginViewModel.Phase.SUCCESS;
        progress.setVisibility(busy ? View.VISIBLE : View.GONE);
        usernameInput.setEnabled(!busy);
        passwordInput.setEnabled(!busy);
        loginButton.setEnabled(!busy);
        loginButton.setText(state.phase() == LoginViewModel.Phase.LOADING
                ? R.string.login_loading
                : R.string.login_action);
        retryButton.setVisibility(state.retryRestore() ? View.VISIBLE : View.GONE);

        Map<String, String> fieldErrors = state.fieldErrors();
        usernameLayout.setError(fieldErrors.get("username"));
        passwordLayout.setError(fieldErrors.get("password"));

        String error = state.errorMessage();
        if (error == null || error.trim().isEmpty()) {
            errorView.setVisibility(View.GONE);
            errorView.setText("");
        } else {
            errorView.setText(error);
            errorView.setVisibility(View.VISIBLE);
        }

        String notice = state.notice();
        if (notice == null || notice.trim().isEmpty()) {
            noticeView.setVisibility(View.GONE);
            noticeView.setText("");
        } else {
            noticeView.setText(notice);
            noticeView.setVisibility(View.VISIBLE);
        }

        if (state.phase() == LoginViewModel.Phase.SUCCESS && !navigated) {
            navigated = true;
            passwordInput.setText("");
            startActivity(new Intent(this, MainActivity.class));
            finish();
        }
    }

    private final class UiStateStoreListener implements com.department.borrowing.presentation
            .UiStateStore.Listener<LoginViewModel.State> {
        @Override
        public void onStateChanged(LoginViewModel.State state) {
            render(state);
        }
    }

    private static final class LoginViewModelFactory implements ViewModelProvider.Factory {
        private final SessionRepository repository;
        private final java.util.concurrent.Executor backgroundExecutor;
        private final java.util.concurrent.Executor mainExecutor;

        LoginViewModelFactory(
                SessionRepository repository,
                java.util.concurrent.Executor backgroundExecutor,
                java.util.concurrent.Executor mainExecutor) {
            this.repository = repository;
            this.backgroundExecutor = backgroundExecutor;
            this.mainExecutor = mainExecutor;
        }

        @NonNull
        @Override
        @SuppressWarnings("unchecked")
        public <T extends ViewModel> T create(@NonNull Class<T> modelClass) {
            if (modelClass.isAssignableFrom(LoginViewModel.class)) {
                return (T) new LoginViewModel(repository, backgroundExecutor, mainExecutor);
            }
            throw new IllegalArgumentException("Unsupported ViewModel: " + modelClass.getName());
        }
    }
}
