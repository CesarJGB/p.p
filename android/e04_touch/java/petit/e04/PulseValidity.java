/*
 * E04.1 — pure validity decision for a finite touch pulse (Apache-2.0).
 *
 * The host estimates the offset between its monotonic clock and Android's
 * SystemClock.uptimeMillis with a bounded interval (see petit.clock_sync).
 * It sends an absolute Android uptime deadline and the width of that
 * interval.  This class is the device-side gate: it never extends the
 * deadline, never compares a host clock with an Android clock, and refuses
 * the pulse when the clock relation is not accredited or when the requested
 * validity is outside the helper's bounded envelope.
 *
 * Kept free of Android imports so the exact decision can be executed by a
 * plain JVM in the offline verifier.
 */
package petit.e04;

public final class PulseValidity {
    public static final String EXPIRED = "expired";
    public static final String BAD_VALIDITY = "bad_validity";
    public static final String CLOCK_UNVERIFIED = "clock_unverified";
    public static final String VALIDITY_TOO_FAR = "validity_too_far";

    private PulseValidity() {
    }

    /**
     * @return null when the pulse may execute; otherwise a stable reject
     *         reason.  An expiry equal to the current uptime is already
     *         expired (the interval is closed at the deadline).
     */
    public static String rejectReason(long nowUptimeMs, long expiryUptimeMs,
                                      long uncertaintyMs,
                                      long maxUncertaintyMs,
                                      long maxValidityLeadMs) {
        if (uncertaintyMs < 0 || uncertaintyMs > maxUncertaintyMs) {
            return CLOCK_UNVERIFIED;
        }
        if (expiryUptimeMs <= 0) {
            return BAD_VALIDITY;
        }
        if (nowUptimeMs >= expiryUptimeMs) {
            return EXPIRED;
        }
        if (maxValidityLeadMs > 0
                && expiryUptimeMs - nowUptimeMs > maxValidityLeadMs) {
            return VALIDITY_TOO_FAR;
        }
        return null;
    }
}