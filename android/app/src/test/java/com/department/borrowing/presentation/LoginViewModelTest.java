package com.department.borrowing.presentation;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.remote.FieldError;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.repository.SessionRepository;
import com.department.borrowing.testutil.TestFakes;
import com.department.borrowing.testutil.TestFakes.FakeAuthApi;
import com.department.borrowing.testutil.TestFakes.FakeTokenStore;
import com.department.borrowing.testutil.TestFakes.MutableClock;
import com.department.borrowing.testutil.TestFakes.RecordingCleaner;

import org.junit.Before;
import org.junit.Test;

import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

public class LoginViewModelTest {

    private static final Instant NOW = Instant.parse("2026-12-22T10:00:00Z");
    private static final Instant ACCESS_FUTURE = Instant.parse("2026-12-22T10:15:00Z");
    private static final Instant REFRESH_FUTURE = Instant.parse("2026-12-29T10:00:00Z");

    private FakeAuthApi api;
    private FakeTokenStore store;
    private RecordingCleaner cleaner;
    private MutableClock clock;
    private SessionRepository repository;
    private LoginViewModel viewModel;
    private final List<LoginViewModel.Phase> phases = new ArrayList<>();

    @Before
    public void setUp() {
        api = new FakeAuthApi();
        store = new FakeTokenStore();
        cleaner = new RecordingCleaner();
        clock = new MutableClock(NOW);
        repository = new SessionRepository(api, store, cleaner, clock);
        viewModel = new LoginViewModel(repository, Runnable::run, Runnable::run);
        viewModel.states().addListener(state -> phases.add(state.phase()));
    }

    private AuthSession validSession() {
        return TestFakes.session("access-1", "refresh-1", ACCESS_FUTURE, REFRESH_FUTURE,
                TestFakes.profile("STUDENT"));
    }

    @Test
    public void emptyCredentialsAreRejectedLocallyWithoutCallingApi() {
        viewModel.login("   ", "");

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.ERROR, state.phase());
        assertEquals("Username is required.", state.fieldErrors().get("username"));
        assertEquals("Password is required.", state.fieldErrors().get("password"));
        assertEquals(0, api.loginCalls);
        assertNull(state.session());
    }

    @Test
    public void successfulLoginEmitsLoadingThenSuccessAndPersistsSession() {
        api.loginResult = ApiResult.success(validSession());

        viewModel.login("student", "secret");

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.SUCCESS, state.phase());
        assertNotNull(state.session());
        assertEquals("access-1", state.session().accessToken());
        assertTrue(phases.contains(LoginViewModel.Phase.LOADING));
        assertEquals(1, api.loginCalls);
        assertEquals("student", api.lastUsername);
        assertEquals("access-1", store.session.accessToken());
    }

    @Test
    public void validationErrorFieldsAreExposedFromServer() {
        api.loginResult = ApiResult.failure(
                ApiResult.Outcome.VALIDATION_ERROR,
                400,
                "VALIDATION_ERROR",
                "Request validation failed.",
                List.of(new FieldError("username", "required", "Username is required.")),
                null);

        viewModel.login("student", "secret");

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.ERROR, state.phase());
        assertEquals("Username is required.", state.fieldErrors().get("username"));
        assertNull(state.errorMessage());
        assertEquals(1, api.loginCalls);
    }

    @Test
    public void invalidLoginShowsServerMessageAndDoesNotPersist() {
        api.loginResult = TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401,
                "INVALID_CREDENTIALS", "Invalid username or password.");

        viewModel.login("student", "wrong");

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.ERROR, state.phase());
        assertEquals("Invalid username or password.", state.errorMessage());
        assertEquals("INVALID_CREDENTIALS", state.errorCode());
        assertNull(store.session);
    }

    @Test
    public void networkInterruptionIsDistinctErrorAndCredentialsAreNotPersisted() {
        api.loginResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0,
                "NETWORK_ERROR", "Unable to reach the server. Check your connection and try again.");

        viewModel.login("student", "secret");

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.ERROR, state.phase());
        assertEquals("NETWORK_ERROR", state.errorCode());
        assertTrue(state.errorMessage().contains("Unable to reach the server"));
        assertNull(store.session);
    }

    @Test
    public void rateLimitedLoginIncludesRetryDelay() {
        api.loginResult = ApiResult.failure(
                ApiResult.Outcome.RATE_LIMITED, 429, "RATE_LIMITED",
                "Too many failed attempts. Try again later.", null, 30L);

        viewModel.login("student", "wrong");

        LoginViewModel.State state = viewModel.states().current();
        assertEquals("RATE_LIMITED", state.errorCode());
        assertTrue(state.errorMessage().contains("30 seconds"));
    }

    @Test
    public void duplicateSubmitWhileLoadingIsIgnored() {
        // Block background work on a queue-like executor to observe the loading state.
        List<Runnable> queued = new ArrayList<>();
        LoginViewModel pendingViewModel = new LoginViewModel(
                repository, queued::add, Runnable::run);
        api.loginResult = ApiResult.success(validSession());

        pendingViewModel.login("student", "secret");
        pendingViewModel.login("student", "secret");

        assertEquals(1, queued.size());
        queued.get(0).run();
        assertEquals(1, api.loginCalls);
        assertEquals(LoginViewModel.Phase.SUCCESS, pendingViewModel.states().current().phase());
    }

    @Test
    public void startRestoresPersistedSession() {
        store.session = validSession();

        viewModel.start();

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.SUCCESS, state.phase());
        assertNotNull(state.session());
        assertTrue(phases.contains(LoginViewModel.Phase.RESTORING));
        assertEquals(0, api.loginCalls);
    }

    @Test
    public void startWithNoSessionShowsIdleSignIn() {
        viewModel.start();

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.IDLE, state.phase());
        assertNull(state.notice());
    }

    @Test
    public void startWithExpiredSessionShowsNoticeAndRequiresSignIn() {
        store.session = TestFakes.session("old-access", "old-refresh",
                Instant.parse("2026-12-22T09:00:00Z"),
                Instant.parse("2026-12-20T09:00:00Z"),
                TestFakes.profile("STUDENT"));

        viewModel.start();

        LoginViewModel.State state = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.IDLE, state.phase());
        assertTrue(state.notice().toLowerCase().contains("expired"));
        assertNull(store.session);
    }

    @Test
    public void restoreNetworkErrorCanBeRetried() {
        store.session = TestFakes.session("old-access", "refresh-1",
                Instant.parse("2026-12-22T09:00:00Z"),
                REFRESH_FUTURE,
                TestFakes.profile("STUDENT"));
        api.refreshResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0, "NETWORK_ERROR", "Offline");

        viewModel.start();

        LoginViewModel.State failed = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.ERROR, failed.phase());
        assertTrue(failed.retryRestore());
        assertNotNull(store.session);

        api.refreshResult = TestFakes.tokenPair(
                "new-access", "refresh-2", ACCESS_FUTURE, REFRESH_FUTURE);
        viewModel.retryRestore();

        LoginViewModel.State retried = viewModel.states().current();
        assertEquals(LoginViewModel.Phase.SUCCESS, retried.phase());
        assertEquals("new-access", retried.session().accessToken());
    }

    @Test
    public void showNoticeIsVisibleInIdleState() {
        viewModel.start();
        viewModel.showNotice("Signed out on this device.");

        assertEquals("Signed out on this device.", viewModel.states().current().notice());
    }
}
