package android.os;

/** Offline stub: a monotonic millisecond clock with a configurable origin. */
public final class SystemClock {
    private static final long BASE = 1_000_000L;
    private static final long OFFSET_MS =
            Long.getLong("e04.stub.clockOffsetMs", 0L);
    private static final long T0 = System.nanoTime();

    private SystemClock() {
    }

    public static long uptimeMillis() {
        return BASE + OFFSET_MS + (System.nanoTime() - T0) / 1_000_000L;
    }
}