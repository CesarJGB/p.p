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
 * Protocol (line oriented, UTF-8, stdout):
 *
 *   E04 READY <token> <max_x> <max_y> <max_pulse_ms> <pid> <sdk>
 *   E04 ACCEPTED <id> <uptime_ms> <duration_ms>
 *   E04 DOWN <id> <down_uptime_ms> <down_ok> <duration_ms>
 *   E04 UP <id> <down_uptime_ms> <up_uptime_ms> <reason> <up_ok>
 *   E04 BUSY <id>
 *   E04 REJECT <id> <reason>
 *   E04 PONG <uptime_ms> <active>
 *   E04 BYE <reason>
 *
 * Commands:
 *   PULSE <token> <id> <x> <y> <duration_ms>
 *   CANCEL <token> <id>
 *   STOP <token>
 *   PING <token>
 *
 * The helper is launched by the host as:
 *   adb shell CLASSPATH=/data/local/tmp/e04touch.jar app_process / \
 *       petit.e04.E04Touch <token> <max_x> <max_y> <max_pulse_ms>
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
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

public final class E04Touch {
    private static final String P = "E04";
    private static final Object LOCK = new Object();
    private static final AtomicReference<Pulse> PENDING = new AtomicReference<>(null);
    private static final AtomicLong CANCEL_ID = new AtomicLong(-1);
    private static final AtomicBoolean STOP = new AtomicBoolean(false);
    private static final AtomicBoolean EOF = new AtomicBoolean(false);
    private static final AtomicBoolean EXIT = new AtomicBoolean(false);

    private static String token;
    private static int maxX;
    private static int maxY;
    private static int maxPulseMs;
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

        Pulse(long id, int x, int y, int durationMs) {
            this.id = id;
            this.x = x;
            this.y = y;
            this.durationMs = durationMs;
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 4) {
            System.err.println("usage: E04Touch <token> <max_x> <max_y> <max_pulse_ms>");
            System.exit(2);
        }
        token = args[0];
        maxX = Integer.parseInt(args[1]);
        maxY = Integer.parseInt(args[2]);
        maxPulseMs = Integer.parseInt(args[3]);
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
                String.valueOf(Build.VERSION.SDK_INT));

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
        CANCEL_ID.set(activeId);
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
            synchronized (LOCK) {
                emit("PONG", String.valueOf(SystemClock.uptimeMillis()),
                        String.valueOf(active));
            }
            return;
        }
        if ("STOP".equals(cmd)) {
            STOP.set(true);
            synchronized (LOCK) {
                CANCEL_ID.set(activeId);
            }
            return;
        }
        if ("CANCEL".equals(cmd)) {
            long id = f.length >= 3 ? parseLong(f[2], -1) : -1;
            synchronized (LOCK) {
                if (active && (id < 0 || id == activeId)) {
                    CANCEL_ID.set(activeId);
                }
            }
            return;
        }
        if ("PULSE".equals(cmd)) {
            if (f.length < 6) {
                emit("REJECT", "-1", "bad_pulse");
                return;
            }
            long id = parseLong(f[2], -1);
            int x = (int) parseLong(f[3], Integer.MIN_VALUE);
            int y = (int) parseLong(f[4], Integer.MIN_VALUE);
            int duration = (int) parseLong(f[5], -1);
            if (id < 0 || x < 0 || y < 0 || x >= maxX || y >= maxY
                    || duration < 1 || duration > maxPulseMs) {
                emit("REJECT", String.valueOf(id), "bounds_or_duration");
                return;
            }
            if (!PENDING.compareAndSet(null, new Pulse(id, x, y, duration))) {
                emit("BUSY", String.valueOf(id));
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
            Pulse pulse = PENDING.getAndSet(null);
            if (pulse != null) {
                startPulse(pulse);
            }
            long now = SystemClock.uptimeMillis();
            synchronized (LOCK) {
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
                    String.valueOf(pulse.durationMs));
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