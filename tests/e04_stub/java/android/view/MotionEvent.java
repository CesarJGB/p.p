package android.view;

/**
 * Offline stub of the one MotionEvent surface used by E04Touch.  It records
 * injected events on stdout so the verifier can assert that no DOWN happened.
 */
public final class MotionEvent extends InputEvent {
    public static final int ACTION_DOWN = 0;
    public static final int ACTION_UP = 1;
    public static final int ACTION_MOVE = 2;
    public static final int TOOL_TYPE_FINGER = 1;

    public static final class PointerProperties {
        public int id;
        public int toolType;
    }

    public static final class PointerCoords {
        public float x;
        public float y;
        public float pressure;
        public float orientation;
        public float size;
    }

    private final long downTime;
    private final long eventTime;
    private final int action;
    private final float x;
    private final float y;

    private MotionEvent(long downTime, long eventTime, int action,
                        float x, float y) {
        this.downTime = downTime;
        this.eventTime = eventTime;
        this.action = action;
        this.x = x;
        this.y = y;
    }

    public static MotionEvent obtain(long downTime, long eventTime, int action,
                                     int pointerCount,
                                     PointerProperties[] properties,
                                     PointerCoords[] coords,
                                     int metaState, int buttonState,
                                     float xPrecision, float yPrecision,
                                     int deviceId, int edgeFlags, int source,
                                     int flags) {
        float x = pointerCount > 0 ? coords[0].x : -1.0f;
        float y = pointerCount > 0 ? coords[0].y : -1.0f;
        return new MotionEvent(downTime, eventTime, action, x, y);
    }

    public void recycle() {
    }

    public int getAction() {
        return action;
    }

    public float getX() {
        return x;
    }

    public float getY() {
        return y;
    }

    public long getDownTime() {
        return downTime;
    }

    public long getEventTime() {
        return eventTime;
    }

    public String describe() {
        String name = action == ACTION_DOWN ? "DOWN"
                : action == ACTION_UP ? "UP"
                : action == ACTION_MOVE ? "MOVE" : ("ACTION_" + action);
        return name + " x=" + x + " y=" + y + " down=" + downTime
                + " event=" + eventTime;
    }
}