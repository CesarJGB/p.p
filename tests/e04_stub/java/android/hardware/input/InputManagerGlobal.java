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
            System.out.println("STUB_INJECT " + ((MotionEvent) event).describe());
            System.out.flush();
        }
        return true;
    }
}