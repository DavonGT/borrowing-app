package com.department.borrowing.data.local;

import androidx.annotation.NonNull;
import androidx.room.ColumnInfo;
import androidx.room.Entity;
import androidx.room.Index;
import androidx.room.PrimaryKey;

/**
 * Durable queue row for offline commands, as defined by OFFLINE_SYNC.md §7.2.
 * No token, password, or Authorization header is stored here.
 */
@Entity(
        tableName = "pending_operation",
        indices = {@Index(value = {"account_id", "idempotency_key"}, unique = true)}
)
public class PendingOperationEntity {
    @PrimaryKey(autoGenerate = true)
    public long id;
    @ColumnInfo(name = "account_id")
    public long accountId;
    @NonNull
    @ColumnInfo(name = "idempotency_key")
    public String idempotencyKey;
    @NonNull
    public String operation;
    @NonNull
    public String method;
    @NonNull
    public String path;
    @NonNull
    @ColumnInfo(name = "body_json")
    public String bodyJson;
    @NonNull
    public String state;
    @ColumnInfo(name = "created_at")
    public long createdAt;
    @ColumnInfo(name = "updated_at")
    public long updatedAt;
    public int attempts;
    @ColumnInfo(name = "next_attempt_at")
    public Long nextAttemptAt;
    @ColumnInfo(name = "last_attempt_at")
    public Long lastAttemptAt;
    @ColumnInfo(name = "last_error_code")
    public String lastErrorCode;
    @ColumnInfo(name = "last_error_message")
    public String lastErrorMessage;
    @ColumnInfo(name = "error_details")
    public String errorDetails;
    @ColumnInfo(name = "depends_on_id")
    public Long dependsOnId;
    @ColumnInfo(name = "lease_token")
    public String leaseToken;
    @ColumnInfo(name = "result_ref")
    public String resultRef;

    public PendingOperationEntity(long accountId, @NonNull String idempotencyKey,
                                  @NonNull String operation, @NonNull String method,
                                  @NonNull String path, @NonNull String bodyJson,
                                  @NonNull String state, long createdAt, long updatedAt) {
        this.accountId = accountId;
        this.idempotencyKey = idempotencyKey;
        this.operation = operation;
        this.method = method;
        this.path = path;
        this.bodyJson = bodyJson;
        this.state = state;
        this.createdAt = createdAt;
        this.updatedAt = updatedAt;
    }
}
