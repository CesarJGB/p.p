/*
 * E04 local Android timing helper (original Petit Automation code, Apache-2.0).
 *
 * This is a deliberately small replacement for the parts of MaaTouch whose
 * guarantees are insufficient for E04:
 *
 *   * MaaTouch accepts a batch but does not acknowledge it, has no expiry and
 *     no preemptive cancellation, and its stdin EOF path does not release an
 *     active contact.  ALAS added a sync extension outside upstream.
 *   * This helper executes at most one finite pulse, enforces its own hard
 *     duration bound, acknowledges DOWN and UP with Android uptime stamps,
 *     accepts a verifiable CANCEL, releases on stdin EOF/STOP and exits.
 *
 * Protocol v2 (line oriented, UTF-8, stdout):
 *
 *   E04 READY <token> <max_x> <max_y> <max_pulse_ms> <pid> <sdk> v2 \
 *       <max_clock_uncertainty_ms> <max_validity_lead_ms>
 *   E04 ACCEPTED <id> <uptime_ms> <duration_ms> <expiry_uptime_ms>
 *   E04 DOWN <id> <down_uptime_ms> <down_ok> <duration_ms>
 *   E04 UP <id> <down_uptime_ms> <up_uptime_ms> <reason> <up_ok>
 *   E04 CANCELLED <id> <pending|pending_stop|none>
 *   E04 BUSY <id>
 *   E04 REJECT <id> <reason>
 *   E04 PONG <uptime_ms> <active> <ping_id>
 *   E04 BYE <reason>
 *
 * Commands:
 *   PULSE <token> <id> <x> <y> <duration_ms> <expiry_uptime_ms> \
 *       <clock_uncertainty_ms>
 *   CANCEL <token> <id>
 *   STOP <token>
 *   PING <token> <ping_id>
 *
 * PULSE carries an absolute Android uptime deadline, not a host clock value
 * and not a fresh duration.  The host derives it conservatively from bounded
 * PING/PONG offset samples.  The helper refuses commands that have already
 * expired, that expire while queued, whose clock uncertainty is too large,
 * or whose expiry lies outside the bounded envelope.  PULSE commands without
 * validity fields are rejected: a v1 host cannot inject a touch through this
 * helper.  CANCEL also removes a still-pending pulse so it can never start a
 * contact later.
 *
 * The helper is launched by the host as:
 *   adb shell CLASSPATH=/data/local/tmp/e04touch.jar app_process / \
 *       petit.e04.E04Touch <token> <max_x> <max_y> <max_pulse_ms> \
 *       [max_clock_uncertainty_ms] [max_validity_lead_ms]
 *
 * It runs as the shell UID (the same identity scrcpy uses for its control
 * socket) and injects with InputManagerGlobal.injectInputEvent.  "down_ok" or
 * "up_ok" means that the Android input service accepted the event, not that
 * the foreground app rendered or reacted to it.  V03 measures receipt in the
 * neutral app separately.
 */
package petit.e04;

import android.os.Build;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.InputEvent;
import android.view.MotionEvent;

import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

public final class E04Touch {
    private static final String P = "E04";
    private static final String PROTOCOL_VERSION = "2";
    private static final int DEFAULT_MAX_CLOCK_UNCERTAINTY_MS = 300;
    private static final int DEFAULT_MAX_VALIDITY_LEAD_MS = 5000;
    private static final Object LOCK = new Object();
    private static final AtomicReference<Pulse> PENDING = new AtomicReference<>(null);
    // Tombstones close the race between taking PENDING and starting the pulse:
    // a CANCEL that finds no pending/active command still prevents that id
    // from creating contact later.  The set is tiny (one host command at a
    // time) and is bounded defensively.
    private static final Set<Long> CANCELLED_PENDING =
            ConcurrentHashMap.newKeySet();
    private static final AtomicLong CANCEL_ID = new AtomicLong(-1);
    private static final AtomicBoolean STOP = new AtomicBoolean(false);
    private static final AtomicBoolean EOF = new AtomicBoolean(false);
    private static final AtomicBoolean EXIT = new AtomicBoolean(false);

    private static String token;
    private static int maxX;
    private static int maxY;
    private static int maxPulseMs;
    private static int maxClockUncertaintyMs;
    private static int maxValidityLeadMs;
    private static PrintStream out;

    private static Object inputManager;
    private static Method injectMethod;

    private static boolean active;
    private static long activeId = -1;
    private static long downUptime;
    private static long deadlineUptime;
    private static int requestedMs;
    private static int activeX;
    private static int activeY;

    private static final MotionEvent.PointerProperties[] POINTER_PROPS =
            new MotionEvent.PointerProperties[1];
    private static final MotionEvent.PointerCoords[] POINTER_COORDS =
            new MotionEvent.PointerCoords[1];

    static {
        MotionEvent.PointerProperties props = new MotionEvent.PointerProperties();
        props.id = 0;
        props.toolType = MotionEvent.TOOL_TYPE_FINGER;
        POINTER_PROPS[0] = props;
        MotionEvent.PointerCoords coords = new MotionEvent.PointerCoords();
        coords.orientation = 0;
        coords.size = 1;
        POINTER_COORDS[0] = coords;
    }

    private static final class Pulse {
        final long id;
        final int x;
        final int y;
        final int durationMs;
        final long expiryUptimeMs;
        final long uncertaintyMs;

        Pulse(long id, int x, int y, int durationMs, long expiryUptimeMs,
              long uncertaintyMs) {
            this.id = id;
            this.x = x;
            this.y = y;
            this.durationMs = durationMs;
            this.expiryUptimeMs = expiryUptimeMs;
            this.uncertaintyMs = uncertaintyMs;
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 4) {
            System.err.println("usage: E04Touch <token> <max_x> <max_y> "
                    + "<max_pulse_ms> [max_clock_uncertainty_ms] "
                    + "[max_validity_lead_ms]");
            System.exit(2);
        }
        token = args[0];
        maxX = Integer.parseInt(args[1]);
        maxY = Integer.parseInt(args[2]);
        maxPulseMs = Integer.parseInt(args[3]);
        maxClockUncertaintyMs = args.length > 4
                ? Integer.parseInt(args[4]) : DEFAULT_MAX_CLOCK_UNCERTAINTY_MS;
        maxValidityLeadMs = args.length > 5
                ? Integer.parseInt(args[5]) : DEFAULT_MAX_VALIDITY_LEAD_MS;
        out = new PrintStream(new FileOutputStream(FileDescriptor.out), true, "UTF-8");

        try {
            initInput();
        } catch (Throwable exc) {
            out.println(P + " FATAL input_init " + exc.getClass().getSimpleName()
                    + ":" + String.valueOf(exc.getMessage()).replace(' ', '_'));
            out.flush();
            System.exit(3);
        }

        emit("READY", token, String.valueOf(maxX), String.valueOf(maxY),
                String.valueOf(maxPulseMs), String.valueOf(android.os.Process.myPid()),
                String.valueOf(Build.VERSION.SDK_INT), PROTOCOL_VERSION,
                String.valueOf(maxClockUncertaintyMs),
                String.valueOf(maxValidityLeadMs));

        Thread reader = new Thread(new Runnable() {
            @Override
            public void run() {
                readLoop();
            }
        }, "e04-stdin");
        reader.setDaemon(true);
        reader.start();
        Thread watchdog = new Thread(new Runnable() {
            @Override
            public void run() {
                watchdogLoop();
            }
        }, "e04-watchdog");
        watchdog.setDaemon(true);
        watchdog.start();

        controlLoop();
    }

    private static void initInput() throws Exception {
        if (Build.VERSION.SDK_INT >= 34) {
            Class<?> cls = Class.forName("android.hardware.input.InputManagerGlobal");
            Method getInstance = cls.getMethod("getInstance");
            inputManager = getInstance.invoke(null);
        } else {
            Class<?> cls = Class.forName("android.hardware.input.InputManager");
            Method getInstance = cls.getDeclaredMethod("getInstance");
            getInstance.setAccessible(true);
            inputManager = getInstance.invoke(null);
        }
        if (inputManager == null) {
            throw new IllegalStateException("null InputManager");
        }
        injectMethod = inputManager.getClass().getMethod(
                "injectInputEvent", InputEvent.class, int.class);
        injectMethod.setAccessible(true);
    }

    private static void emit(String kind, Object... fields) {
        StringBuilder sb = new StringBuilder(160);
        sb.append(P).append(' ').append(kind);
        for (Object field : fields) {
            sb.append(' ').append(String.valueOf(field));
        }
        out.println(sb.toString());
        out.flush();
    }

    private static void readLoop() {
        try {
            BufferedReader in = new BufferedReader(
                    new InputStreamReader(System.in, StandardCharsets.UTF_8));
            String line;
            while ((line = in.readLine()) != null) {
                handleLine(line.trim());
            }
        } catch (Throwable ignored) {
            // EOF or a broken adb stream: fall through to the safe release.
        }
        EOF.set(true);
        STOP.set(true);
        // A pulse that was still queued must never start after the input
        // stream disappears; EOF is a cancellation, not a delayed delivery.
        synchronized (LOCK) {
            PENDING.set(null);
            CANCEL_ID.set(activeId);
        }
    }

    private static void handleLine(String line) {
        if (line.isEmpty()) {
            return;
        }
        String[] f = line.split("\\s+");
        if (f.length < 2) {
            return;
        }
        String cmd = f[0].toUpperCase();
        if (!token.equals(f[1])) {
            return; // stale session: ignore without changing a contact
        }
        if ("PING".equals(cmd)) {
            String pingId = f.length >= 3 ? f[2] : "-1";
            synchronized (LOCK) {
                emit("PONG", String.valueOf(SystemClock.uptimeMillis()),
                        String.valueOf(active), pingId);
            }
            return;
        }
        if ("STOP".equals(cmd)) {
            STOP.set(true);
            synchronized (LOCK) {
                Pulse pending = PENDING.getAndSet(null);
                if (pending != null) {
                    // There was no contact: report the pending pulse as
                    // cancelled so the host does not wait for an impossible UP.
                    emit("CANCELLED", String.valueOf(pending.id),
                            "pending_stop");
                }
                CANCEL_ID.set(activeId);
            }
            return;
        }
        if ("CANCEL".equals(cmd)) {
            long id = f.length >= 3 ? parseLong(f[2], -1) : -1;
            synchronized (LOCK) {
                Pulse pending = PENDING.get();
                if (pending != null && (id < 0 || id == pending.id)) {
                    PENDING.set(null);
                    emit("CANCELLED", String.valueOf(pending.id), "pending");
                    return;
                }
                if (active && (id < 0 || id == activeId)) {
                    CANCEL_ID.set(activeId);
                } else {
                    // No pending/active contact: leave a tombstone so a
                    // concurrently-started pulse with this id cannot inject.
                    if (id >= 0) {
                        if (CANCELLED_PENDING.size() > 64) {
                            CANCELLED_PENDING.clear();
                        }
                        CANCELLED_PENDING.add(id);
                    }
                    emit("CANCELLED", String.valueOf(id), "none");
                }
            }
            return;
        }
        if ("PULSE".equals(cmd)) {
            if (f.length < 8) {
                // v1 commands have no validity fields and cannot prove that
                // they are still current; never execute them.
                emit("REJECT", "-1", "missing_validity");
                return;
            }
            long id = parseLong(f[2], -1);
            int x = (int) parseLong(f[3], Integer.MIN_VALUE);
            int y = (int) parseLong(f[4], Integer.MIN_VALUE);
            int duration = (int) parseLong(f[5], -1);
            long expiry = parseLong(f[6], -1);
            long uncertainty = parseLong(f[7], -1);
            if (id < 0 || x < 0 || y < 0 || x >= maxX || y >= maxY
                    || duration < 1 || duration > maxPulseMs) {
                emit("REJECT", String.valueOf(id), "bounds_or_duration");
                return;
            }
            synchronized (LOCK) {
                long now = SystemClock.uptimeMillis();
                String reject = PulseValidity.rejectReason(
                        now, expiry, uncertainty, maxClockUncertaintyMs,
                        maxValidityLeadMs);
                if (reject != null) {
                    emit("REJECT", String.valueOf(id), reject);
                    return;
                }
                if (!PENDING.compareAndSet(null,
                        new Pulse(id, x, y, duration, expiry, uncertainty))) {
                    emit("BUSY", String.valueOf(id));
                }
            }
        }
    }

    private static long parseLong(String value, long fallback) {
        try {
            return Long.parseLong(value);
        } catch (NumberFormatException exc) {
            return fallback;
        }
    }

    private static void controlLoop() throws InterruptedException {
        while (!EXIT.get()) {
            long now = SystemClock.uptimeMillis();
            synchronized (LOCK) {
                Pulse pulse = PENDING.getAndSet(null);
                if (pulse != null) {
                    startPulse(pulse);
                }
                if (active) {
                    long cancel = CANCEL_ID.get();
                    if (STOP.get() || (cancel >= 0 && cancel == activeId)) {
                        finishPulse(STOP.get() ? "stop" : "cancelled", now);
                    } else if (now >= deadlineUptime) {
                        finishPulse("completed", now);
                    }
                }
            }
            if (EOF.get() && !active) {
                EXIT.set(true);
                emit("BYE", "eof");
                break;
            }
            if (STOP.get() && !active) {
                EXIT.set(true);
                emit("BYE", "stop");
                break;
            }
            Thread.sleep(1);
        }
        out.flush();
        // Give adb a moment to drain the final ack before the process exits.
        Thread.sleep(30);
        System.exit(0);
    }

    private static void startPulse(Pulse pulse) {
        long now = SystemClock.uptimeMillis();
        synchronized (LOCK) {
            if (active) {
                emit("BUSY", String.valueOf(pulse.id));
                return;
            }
            if (STOP.get() || EOF.get()) {
                emit("REJECT", String.valueOf(pulse.id), "stopping");
                return;
            }
            if (CANCELLED_PENDING.remove(pulse.id)) {
                // A CANCEL arrived in the narrow window before the control
                // loop took the pulse; never create contact for it.
                emit("REJECT", String.valueOf(pulse.id), "cancelled");
                return;
            }
            // The pulse may have waited behind an active contact.  Re-check
            // the absolute Android deadline immediately before DOWN: being
            // fresh when the line was parsed is not enough.  No DOWN is
            // injected if the command is no longer provably current.
            now = SystemClock.uptimeMillis();
            String reject = PulseValidity.rejectReason(
                    now, pulse.expiryUptimeMs, pulse.uncertaintyMs,
                    maxClockUncertaintyMs, maxValidityLeadMs);
            if (reject != null) {
                emit("REJECT", String.valueOf(pulse.id), reject);
                return;
            }
            active = true;
            activeId = pulse.id;
            activeX = pulse.x;
            activeY = pulse.y;
            downUptime = now;
            deadlineUptime = now + pulse.durationMs;
            requestedMs = pulse.durationMs;
            boolean ok = inject(MotionEvent.ACTION_DOWN, pulse.x, pulse.y,
                    downUptime, downUptime, 1.0f);
            emit("ACCEPTED", String.valueOf(pulse.id), String.valueOf(now),
                    String.valueOf(pulse.durationMs),
                    String.valueOf(pulse.expiryUptimeMs));
            emit("DOWN", String.valueOf(pulse.id), String.valueOf(downUptime),
                    String.valueOf(ok), String.valueOf(pulse.durationMs));
            if (!ok) {
                // The input service refused DOWN: there is no contact to keep.
                active = false;
                CANCEL_ID.set(-1);
                emit("UP", String.valueOf(pulse.id), String.valueOf(downUptime),
                        String.valueOf(SystemClock.uptimeMillis()), "down_failed",
                        "false");
            }
        }
    }

    private static void finishPulse(String reason, long now) {
        // Caller holds LOCK.
        if (!active) {
            return;
        }
        long id = activeId;
        long down = downUptime;
        boolean ok = inject(MotionEvent.ACTION_UP, activeX, activeY, down, now, 0.0f);
        active = false;
        CANCEL_ID.set(-1);
        emit("UP", String.valueOf(id), String.valueOf(down),
                String.valueOf(now), reason, String.valueOf(ok));
    }

    private static void watchdogLoop() {
        while (!EXIT.get()) {
            try {
                Thread.sleep(2);
            } catch (InterruptedException ignored) {
                return;
            }
            long now = SystemClock.uptimeMillis();
            synchronized (LOCK) {
                if (active && now > deadlineUptime + 60) {
                    finishPulse("watchdog", now);
                }
            }
        }
    }

    private static boolean inject(int action, int x, int y,
                                  long downTime, long eventTime,
                                  float pressure) {
        try {
            POINTER_COORDS[0].x = x;
            POINTER_COORDS[0].y = y;
            POINTER_COORDS[0].pressure = pressure;
            MotionEvent event = MotionEvent.obtain(
                    downTime, eventTime, action, 1,
                    POINTER_PROPS, POINTER_COORDS,
                    0, 0, 1.0f, 1.0f, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
            try {
                Object result = injectMethod.invoke(inputManager, event, 0);
                return Boolean.TRUE.equals(result);
            } finally {
                event.recycle();
            }
        } catch (Throwable exc) {
            return false;
        }
    }
}