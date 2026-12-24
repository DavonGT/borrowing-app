package com.department.borrowing.ui;

import android.content.Intent;
import android.os.Bundle;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;

import androidx.annotation.NonNull;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import androidx.lifecycle.ViewModel;
import androidx.lifecycle.ViewModelProvider;

import com.department.borrowing.AppContainer;
import com.department.borrowing.BorrowingApplication;
import com.department.borrowing.R;
import com.department.borrowing.data.session.UserProfile;
import com.department.borrowing.presentation.SessionViewModel;
import com.department.borrowing.repository.SessionRepository;
import com.google.android.material.button.MaterialButton;
import com.google.android.material.progressindicator.CircularProgressIndicator;

import java.util.List;

/** Authenticated shell screen; product workflows are added by later milestones. */
public final class MainActivity extends AppCompatActivity {

    private SessionViewModel viewModel;
    private UiStateStoreListener listener;
    private TextView noticeView;
    private TextView errorView;
    private TextView nameView;
    private TextView usernameView;
    private TextView roleView;
    private TextView permissionsView;
    private View accountDetails;
    private CircularProgressIndicator progress;
    private MaterialButton retryButton;
    private MaterialButton signOutButton;
    private boolean navigated;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        setContentView(R.layout.activity_main);
        bindViews();

        try {
            AppContainer container = ((BorrowingApplication) getApplication()).container();
            SessionRepository repository = container.sessionRepository();
            SessionViewModelFactory factory = new SessionViewModelFactory(
                    repository, container.backgroundExecutor(), container.mainExecutor());
            viewModel = new ViewModelProvider(this, factory).get(SessionViewModel.class);
        } catch (RuntimeException e) {
            showConfigurationError();
            return;
        }

        listener = new UiStateStoreListener();
        viewModel.states().addListener(listener);
        retryButton.setOnClickListener(view -> viewModel.retry());
        signOutButton.setOnClickListener(view -> confirmSignOut());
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
        noticeView = findViewById(R.id.home_notice);
        errorView = findViewById(R.id.home_error);
        nameView = findViewById(R.id.account_name);
        usernameView = findViewById(R.id.account_username);
        roleView = findViewById(R.id.account_role);
        permissionsView = findViewById(R.id.account_permissions);
        accountDetails = findViewById(R.id.account_details);
        progress = findViewById(R.id.home_progress);
        retryButton = findViewById(R.id.retry_button);
        signOutButton = findViewById(R.id.sign_out_button);
    }

    private void showConfigurationError() {
        progress.setVisibility(View.GONE);
        errorView.setText(R.string.configuration_error);
        errorView.setVisibility(View.VISIBLE);
    }

    private void confirmSignOut() {
        new AlertDialog.Builder(this)
                .setTitle(R.string.sign_out_confirm_title)
                .setMessage(R.string.sign_out_confirm_message)
                .setNegativeButton(R.string.cancel_action, null)
                .setPositiveButton(R.string.sign_out_confirm_action,
                        (dialog, which) -> viewModel.logout())
                .show();
    }

    private void render(SessionViewModel.State state) {
        switch (state.phase()) {
            case LOADING:
            case SIGNING_OUT:
                progress.setVisibility(View.VISIBLE);
                accountDetails.setVisibility(View.GONE);
                errorView.setVisibility(View.GONE);
                retryButton.setVisibility(View.GONE);
                noticeView.setVisibility(View.GONE);
                break;
            case ERROR:
                progress.setVisibility(View.GONE);
                accountDetails.setVisibility(View.GONE);
                noticeView.setVisibility(View.GONE);
                errorView.setText(state.errorMessage());
                errorView.setVisibility(View.VISIBLE);
                retryButton.setVisibility(state.retryable() ? View.VISIBLE : View.GONE);
                break;
            case AUTHENTICATED:
                progress.setVisibility(View.GONE);
                errorView.setVisibility(View.GONE);
                retryButton.setVisibility(View.GONE);
                accountDetails.setVisibility(View.VISIBLE);
                bindAccount(state.session().user());
                if (state.notice() == null || state.notice().trim().isEmpty()) {
                    noticeView.setVisibility(View.GONE);
                    noticeView.setText("");
                } else {
                    noticeView.setText(state.notice());
                    noticeView.setVisibility(View.VISIBLE);
                }
                break;
            case UNAUTHENTICATED:
                navigateToLogin(state.errorMessage());
                break;
            case SIGNED_OUT:
                navigateToLogin(state.warning());
                break;
            default:
                break;
        }
    }

    private void bindAccount(UserProfile user) {
        nameView.setText(user.fullName());
        usernameView.setText(user.username());
        roleView.setText(getString(R.string.account_role_label, user.role()));
        List<String> permissions = user.permissions();
        String permissionsText = permissions.isEmpty()
                ? getString(R.string.account_permissions_none)
                : String.join(", ", permissions);
        permissionsView.setText(getString(R.string.account_permissions_label, permissionsText));
    }

    private void navigateToLogin(String notice) {
        if (navigated) {
            return;
        }
        navigated = true;
        Intent intent = new Intent(this, LoginActivity.class);
        if (notice != null && !notice.trim().isEmpty()) {
            intent.putExtra(LoginActivity.EXTRA_NOTICE, notice);
        }
        startActivity(intent);
        finish();
    }

    private final class UiStateStoreListener implements com.department.borrowing.presentation
            .UiStateStore.Listener<SessionViewModel.State> {
        @Override
        public void onStateChanged(SessionViewModel.State state) {
            render(state);
        }
    }

    private static final class SessionViewModelFactory implements ViewModelProvider.Factory {
        private final SessionRepository repository;
        private final java.util.concurrent.Executor backgroundExecutor;
        private final java.util.concurrent.Executor mainExecutor;

        SessionViewModelFactory(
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
            if (modelClass.isAssignableFrom(SessionViewModel.class)) {
                return (T) new SessionViewModel(repository, backgroundExecutor, mainExecutor);
            }
            throw new IllegalArgumentException("Unsupported ViewModel: " + modelClass.getName());
        }
    }
}
