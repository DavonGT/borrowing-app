package com.department.borrowing.data.remote;

import com.department.borrowing.data.session.AuthSession;
import com.department.borrowing.data.session.TokenPair;
import com.department.borrowing.data.session.UserProfile;

/** Authentication endpoints from API_SPECIFICATION.md §4. */
public interface AuthApi {

    ApiResult<AuthSession> login(String username, String password);

    ApiResult<TokenPair> refresh(String refreshToken);

    ApiResult<UserProfile> me(String accessToken);

    ApiResult<Void> logout(String accessToken);
}
