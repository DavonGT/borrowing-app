package com.department.borrowing.presentation;

import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.Executor;

/** Observable immutable UI state delivered on the main thread. */
public final class UiStateStore<T> {

    public interface Listener<T> {
        void onStateChanged(T state);
    }

    private final List<Listener<T>> listeners = new CopyOnWriteArrayList<>();
    private volatile T current;

    public UiStateStore(T initialState) {
        this.current = initialState;
    }

    public T current() {
        return current;
    }

    public void addListener(Listener<T> listener) {
        listeners.add(listener);
        listener.onStateChanged(current);
    }

    public void removeListener(Listener<T> listener) {
        listeners.remove(listener);
    }

    void publish(T state, Executor mainExecutor) {
        current = state;
        mainExecutor.execute(() -> {
            for (Listener<T> listener : listeners) {
                listener.onStateChanged(state);
            }
        });
    }
}
