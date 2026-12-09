package android.hardware.input;

import android.view.InputEvent;
import android.view.MotionEvent;

/** Offline stub that accepts events and records them for the verifier. */
public final class InputManagerGlobal {
    private static final InputManagerGlobal INSTANCE = new InputManagerGlobal();

    private InputManagerGlobal() {
    }

    public static InputManagerGlobal getInstance() {
        return INSTANCE;
    }

    public boolean injectInputEvent(InputEvent event, int mode) {
        if (event instanceof MotionEvent) {
            MotionEvent motion = (MotionEvent) event;
            System.out.println("STUB_INJECT " + motion.describe());
            System.out.flush();
            if (motion.getAction() == MotionEvent.ACTION_UP
                    && Boolean.getBoolean("e04.stub.failUp")) {
                return false;
            }
            if (motion.getAction() == MotionEvent.ACTION_MOVE
                    && Boolean.getBoolean("e04.stub.failMove")) {
                return false;
            }
            if (motion.getAction() == MotionEvent.ACTION_DOWN
                    && Boolean.getBoolean("e04.stub.failDown")) {
                return false;
            }
        }
        return true;
    }
}