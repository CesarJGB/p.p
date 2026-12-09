package petit.e04.neutral;

import android.app.Activity;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Log;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;

import java.io.BufferedWriter;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * E04/V03 neutral receiver.
 *
 * Every MotionEvent DOWN/UP/CANCEL is appended to
 * {@code files/e04_events.jsonl} with both the kernel-supplied event time and
 * the callback uptime.  The view is a solid colour while the contact is down,
 * so the scrcpy stream can be used to measure visual response separately from
 * the touch event.
 *
 * This is deliberately not a game and not a service: it is a measurable
 * receiver for the actuator comparison.
 */
public class MainActivity extends Activity {
    private static final String TAG = "E04NEUTRAL";
    private static final String FILE_NAME = "e04_events.jsonl";

    private EventView view;
    private BufferedWriter writer;
    private File logFile;
    private int contactSeq = 0;
    private long downEventTime = -1;
    private int events = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        view = new EventView(this);
        setContentView(view);
        setImmersive();

        logFile = new File(getFilesDir(), FILE_NAME);
        try {
            // Truncate: one app launch is one measurement run.
            writer = new BufferedWriter(new OutputStreamWriter(
                    new FileOutputStream(logFile, false), StandardCharsets.UTF_8));
            writeLine("{\"event\":\"app_start\",\"uptime_ms\":" + SystemClock.uptimeMillis()
                    + ",\"wall_ms\":" + System.currentTimeMillis()
                    + ",\"pkg\":\"petit.e04.neutral\"}");
            writer.flush();
        } catch (IOException exc) {
            Log.e(TAG, "cannot open log", exc);
        }
        Log.i(TAG, "ready log=" + logFile.getAbsolutePath());
    }

    private void setImmersive() {
        getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                        | View.SYSTEM_UI_FLAG_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_STABLE);
    }

    private synchronized void writeLine(String line) {
        if (writer == null) {
            return;
        }
        try {
            writer.write(line);
            writer.write('\n');
            writer.flush();
            events++;
        } catch (IOException exc) {
            Log.e(TAG, "log write failed", exc);
        }
    }

    private static String actionName(int action) {
        switch (action & MotionEvent.ACTION_MASK) {
            case MotionEvent.ACTION_DOWN: return "down";
            case MotionEvent.ACTION_UP: return "up";
            case MotionEvent.ACTION_CANCEL: return "cancel";
            case MotionEvent.ACTION_MOVE: return "move";
            case MotionEvent.ACTION_POINTER_DOWN: return "pointer_down";
            case MotionEvent.ACTION_POINTER_UP: return "pointer_up";
            default: return "other_" + action;
        }
    }

    private void record(MotionEvent ev) {
        int masked = ev.getActionMasked();
        long eventTime = ev.getEventTime();
        long now = SystemClock.uptimeMillis();
        String action = actionName(ev.getAction());
        if (masked == MotionEvent.ACTION_DOWN) {
            contactSeq++;
            downEventTime = eventTime;
            view.setContact(true);
        } else if (masked == MotionEvent.ACTION_UP || masked == MotionEvent.ACTION_CANCEL) {
            view.setContact(false);
        }
        StringBuilder sb = new StringBuilder(256);
        sb.append('{')
          .append("\"event\":\"").append(action).append("\",")
          .append("\"action\":").append(ev.getAction()).append(',')
          .append("\"seq\":").append(contactSeq).append(',')
          .append("\"event_time_ms\":").append(eventTime).append(',')
          .append("\"uptime_ms\":").append(now).append(',')
          .append("\"down_time_ms\":").append(ev.getDownTime()).append(',')
          .append("\"x\":").append(round(ev.getX())).append(',')
          .append("\"y\":").append(round(ev.getY())).append(',')
          .append("\"pressure\":").append(round(ev.getPressure())).append(',')
          .append("\"pointer_count\":").append(ev.getPointerCount()).append(',')
          .append("\"source\":").append(ev.getSource()).append(',')
          .append("\"device_id\":").append(ev.getDeviceId()).append(',')
          .append("\"flags\":").append(ev.getFlags()).append(',')
          .append("\"down_time_ms_event\":").append(downEventTime).append(',')
          .append("\"events\":").append(events + 1)
          .append('}');
        writeLine(sb.toString());
        Log.i(TAG, sb.toString());
        view.setStatus(action, eventTime, now, contactSeq);
    }

    private static double round(float value) {
        return Math.round(value * 1000.0) / 1000.0;
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        record(event);
        return true;
    }

    @Override
    protected void onDestroy() {
        synchronized (this) {
            if (writer != null) {
                try {
                    writer.flush();
                    writer.close();
                } catch (IOException ignored) {
                }
                writer = null;
            }
        }
        super.onDestroy();
    }

    private static final class EventView extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private boolean pressed = false;
        private String status = "waiting";

        EventView(Context context) {
            super(context);
            setFocusable(true);
            setFocusableInTouchMode(true);
            paint.setColor(Color.WHITE);
            paint.setTextSize(44f);
        }

        void setContact(boolean value) {
            pressed = value;
            invalidate();
        }

        void setStatus(String action, long eventTime, long uptime, int seq) {
            SimpleDateFormat fmt = new SimpleDateFormat("HH:mm:ss.SSS", Locale.US);
            status = fmt.format(new Date()) + "  " + action + "  evt=" + eventTime
                    + "  now=" + uptime + "  seq=" + seq;
            invalidate();
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            canvas.drawColor(pressed ? Color.rgb(0, 220, 60) : Color.rgb(8, 8, 16));
            paint.setColor(pressed ? Color.BLACK : Color.WHITE);
            canvas.drawText(status, 40f, 80f, paint);
            paint.setTextSize(80f);
            canvas.drawText(pressed ? "CONTACT DOWN" : "CONTACT UP", 40f, 200f, paint);
            paint.setTextSize(44f);
        }
    }
}