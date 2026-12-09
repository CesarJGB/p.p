package petit.e04;

/** Focused, dependency-free execution of the device-side E04.1 gate. */
public final class PulseValidityCheck {
    private static int checks;
    private static int failures;

    private PulseValidityCheck() {
    }

    private static void expect(String name, String expected, String actual) {
        checks++;
        boolean ok = expected == null ? actual == null : expected.equals(actual);
        if (!ok) {
            failures++;
            System.out.println("FAIL " + name + " expected=" + expected
                    + " actual=" + actual);
        }
    }

    public static void main(String[] args) {
        long maxUncertainty = 300;
        long maxLead = 5000;
        expect("fresh", null, PulseValidity.rejectReason(
                10_000, 10_500, 120, maxUncertainty, maxLead));
        expect("at_deadline_is_expired", PulseValidity.EXPIRED,
                PulseValidity.rejectReason(
                        10_500, 10_500, 120, maxUncertainty, maxLead));
        expect("just_before_deadline", null, PulseValidity.rejectReason(
                10_499, 10_500, 120, maxUncertainty, maxLead));
        expect("expired_in_transport", PulseValidity.EXPIRED,
                PulseValidity.rejectReason(
                        11_000, 10_900, 120, maxUncertainty, maxLead));
        expect("uncertainty_too_large", PulseValidity.CLOCK_UNVERIFIED,
                PulseValidity.rejectReason(
                        10_000, 10_500, 301, maxUncertainty, maxLead));
        expect("negative_uncertainty", PulseValidity.CLOCK_UNVERIFIED,
                PulseValidity.rejectReason(
                        10_000, 10_500, -1, maxUncertainty, maxLead));
        expect("validity_too_far", PulseValidity.VALIDITY_TOO_FAR,
                PulseValidity.rejectReason(
                        10_000, 16_000, 120, maxUncertainty, maxLead));
        expect("bad_expiry", PulseValidity.BAD_VALIDITY,
                PulseValidity.rejectReason(
                        10_000, 0, 120, maxUncertainty, maxLead));
        expect("unverified_clock_never_touches", PulseValidity.CLOCK_UNVERIFIED,
                PulseValidity.rejectReason(
                        10_000, 10_001, 10_000, maxUncertainty, maxLead));
        // The same decision is re-evaluated immediately before DOWN; a pulse
        // that was fresh at parse time but crossed its deadline while queued
        // must be refused at execution.
        expect("execution_recheck_expired", PulseValidity.EXPIRED,
                PulseValidity.rejectReason(
                        10_800, 10_700, 120, maxUncertainty, maxLead));

        if (failures != 0) {
            System.out.println("PulseValidity " + failures + "/" + checks
                    + " FAILED");
            System.exit(1);
        }
        System.out.println("PulseValidity " + checks + "/" + checks + " PASS");
    }
}