package com.department.borrowing.data.remote;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertThrows;

import com.google.gson.Gson;

import org.junit.Test;

import okhttp3.OkHttpClient;

public class ApiClientTest {

    private static ApiClient client(String baseUrl) {
        return new ApiClient(baseUrl, new OkHttpClient(), new Gson());
    }

    @Test
    public void acceptsHttpsBaseAndNormalizesTrailingSlash() {
        ApiClient api = client("https://api.example.edu");
        assertEquals("https://api.example.edu/", api.baseUrl().toString());
        assertEquals(
                "https://api.example.edu/api/v1/auth/login/",
                api.requestBuilder("api/v1/auth/login/").build().url().toString());
    }

    @Test
    public void rejectsMissingHttpAndMalformedBaseUrls() {
        assertThrows(IllegalArgumentException.class, () -> client(""));
        assertThrows(IllegalArgumentException.class, () -> client("   "));
        assertThrows(IllegalArgumentException.class, () -> client("http://api.example.edu/"));
        assertThrows(IllegalArgumentException.class, () -> client("https://"));
    }

    @Test
    public void rejectsAbsoluteOrLeadingSlashRelativePaths() {
        ApiClient api = client("https://api.example.edu/");
        assertThrows(IllegalArgumentException.class, () -> api.requestBuilder("/auth/login/"));
        assertThrows(IllegalArgumentException.class, () -> api.requestBuilder("https://evil.example/"));
        assertThrows(IllegalArgumentException.class, () -> api.requestBuilder(""));
    }
}
