package com.department.borrowing.data.session;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Objects;

/** Authenticated account profile returned by the backend. */
public final class UserProfile {

    private final long id;
    private final String username;
    private final String fullName;
    private final String email;
    private final String role;
    private final String borrowerType;
    private final boolean active;
    private final List<String> permissions;

    public UserProfile(
            long id,
            String username,
            String fullName,
            String email,
            String role,
            String borrowerType,
            boolean active,
            List<String> permissions) {
        this.id = id;
        this.username = Objects.requireNonNull(username, "username");
        this.fullName = Objects.requireNonNull(fullName, "fullName");
        this.email = email;
        this.role = Objects.requireNonNull(role, "role");
        this.borrowerType = borrowerType;
        this.active = active;
        this.permissions = permissions == null
                ? Collections.emptyList()
                : Collections.unmodifiableList(new ArrayList<>(permissions));
    }

    public long id() {
        return id;
    }

    public String username() {
        return username;
    }

    public String fullName() {
        return fullName;
    }

    public String email() {
        return email;
    }

    public String role() {
        return role;
    }

    public String borrowerType() {
        return borrowerType;
    }

    public boolean isActive() {
        return active;
    }

    public List<String> permissions() {
        return permissions;
    }

    public boolean hasPermission(String permissionCode) {
        return permissions.contains(permissionCode);
    }
}
