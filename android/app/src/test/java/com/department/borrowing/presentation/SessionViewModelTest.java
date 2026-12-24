package com.department.borrowing.presentation;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import com.department.borrowing.data.remote.ApiResult;
import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.UserProfile;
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

public class SessionViewModelTest {

    private static final Instant NOW = Instant.parse("2026-12-22T10:00:00Z");
    private static final Instant ACCESS_FUTURE = Instant.parse("2026-12-22T10:15:00Z");
    private static final Instant REFRESH_FUTURE = Instant.parse("2026-12-29T10:00:00Z");
    private static final Instant ACCESS_PAST = Instant.parse("2026-12-22T09:45:00Z");
    private static final Instant REFRESH_PAST = Instant.parse("2026-12-20T10:00:00Z");

    private FakeAuthApi api;
    private FakeTokenStore store;
    private RecordingCleaner cleaner;
    private MutableClock clock;
    private SessionRepository repository;
    private SessionViewModel viewModel;
    private final List<SessionViewModel.Phase> phases = new ArrayList<>();

    @Before
    public void setUp() {
        api = new FakeAuthApi();
        store = new FakeTokenStore();
        cleaner = new RecordingCleaner();
        clock = new MutableClock(NOW);
        repository = new SessionRepository(api, store, cleaner, clock);
        viewModel = new SessionViewModel(repository, Runnable::run, Runnable::run);
        viewModel.states().addListener(state -> phases.add(state.phase()));
    }

    private AuthSession validSession() {
        return TestFakes.session("access-1", "refresh-1", ACCESS_FUTURE, REFRESH_FUTURE,
                TestFakes.profile("STUDENT"));
    }

    @Test
    public void startRestoresSessionAndRefreshesCurrentProfile() {
        store.session = validSession();
        UserProfile staff = TestFakes.profile("STAFF", "APPROVE_REQUEST");
        api.meResult = ApiResult.success(staff);

        viewModel.start();

        SessionViewModel.State state = viewModel.states().current();
        assertEquals(SessionViewModel.Phase.AUTHENTICATED, state.phase());
        assertEquals("STAFF", state.session().user().role());
        assertTrue(state.session().user().hasPermission("APPROVE_REQUEST"));
        assertEquals(1, api.meCalls);
        assertEquals("access-1", api.meTokens.get(0));
    }

    @Test
    public void startWithExpiredSessionBecomesUnauthenticated() {
        store.session = TestFakes.session("old-access", "old-refresh", ACCESS_PAST,
                REFRESH_PAST, TestFakes.profile("STUDENT"));

        viewModel.start();

        assertEquals(SessionViewModel.Phase.UNAUTHENTICATED,
                viewModel.states().current().phase());
        assertNull(store.session);
        assertEquals(0, api.meCalls);
    }

    @Test
    public void startWithNetworkInterruptionShowsRetryableErrorAndRetainsCredentials() {
        store.session = TestFakes.session("old-access", "refresh-1", ACCESS_PAST,
                REFRESH_FUTURE, TestFakes.profile("STUDENT"));
        api.refreshResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0, "NETWORK_ERROR", "Offline");

        viewModel.start();

        SessionViewModel.State state = viewModel.states().current();
        assertEquals(SessionViewModel.Phase.ERROR, state.phase());
        assertTrue(state.retryable());
        assertNotNull(store.session);

        api.refreshResult = TestFakes.tokenPair(
                "new-access", "refresh-2", ACCESS_FUTURE, REFRESH_FUTURE);
        api.meResult = ApiResult.success(TestFakes.profile("STUDENT"));
        viewModel.retry();

        assertEquals(SessionViewModel.Phase.AUTHENTICATED,
                viewModel.states().current().phase());
        assertEquals("new-access", api.meTokens.get(0));
    }

    @Test
    public void profileRejectionEndsSessionAndRequiresSignIn() {
        store.session = validSession();
        api.meResult = TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401, "TOKEN_EXPIRED", "Expired.");
        api.refreshResult = TestFakes.failure(
                ApiResult.Outcome.AUTHENTICATION_ERROR, 401, "INVALID_REFRESH_TOKEN", "Invalid.");

        viewModel.start();

        assertEquals(SessionViewModel.Phase.UNAUTHENTICATED,
                viewModel.states().current().phase());
        assertNull(store.session);
    }

    @Test
    public void offlineProfileLookupKeepsSavedAccountDetailsWithNotice() {
        store.session = validSession();
        api.meResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0, "NETWORK_ERROR", "Offline");

        viewModel.start();

        SessionViewModel.State state = viewModel.states().current();
        assertEquals(SessionViewModel.Phase.AUTHENTICATED, state.phase());
        assertTrue(state.notice().contains("Offline"));
        assertNotNull(state.session());
    }

    @Test
    public void logoutEmitsSigningOutThenSignedOutAndClearsEverything() {
        store.session = validSession();
        api.meResult = ApiResult.success(TestFakes.profile("STUDENT"));
        api.logoutResult = ApiResult.success(204, null);
        viewModel.start();
        phases.clear();

        viewModel.logout();

        SessionViewModel.State state = viewModel.states().current();
        assertEquals(SessionViewModel.Phase.SIGNED_OUT, state.phase());
        assertNull(state.warning());
        assertTrue(phases.contains(SessionViewModel.Phase.SIGNING_OUT));
        assertTrue(phases.contains(SessionViewModel.Phase.SIGNED_OUT));
        assertNull(store.session);
        assertEquals(1, cleaner.calls);
        assertEquals(1, api.logoutCalls);
    }

    @Test
    public void offlineLogoutSignsOutLocallyWithServerSessionWarning() {
        store.session = validSession();
        api.meResult = ApiResult.success(TestFakes.profile("STUDENT"));
        api.logoutResult = TestFakes.failure(
                ApiResult.Outcome.NETWORK_ERROR, 0, "NETWORK_ERROR", "Offline");
        viewModel.start();

        viewModel.logout();

        SessionViewModel.State state = viewModel.states().current();
        assertEquals(SessionViewModel.Phase.SIGNED_OUT, state.phase());
        assertNotNull(state.warning());
        assertTrue(state.warning().toLowerCase().contains("server session"));
        assertNull(store.session);
        assertEquals(1, cleaner.calls);
    }
}
