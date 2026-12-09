"""P12: autonomous camera orientation from perception (offline-first).

Public surface:

* :class:`~petit.orientation.types.CameraMotionEstimate` / ``CameraMotionConfig``
* :func:`~petit.orientation.motion.estimate_camera_motion`
* :class:`~petit.orientation.controller.OrientationController`
* :class:`~petit.orientation.actuator.VirtualDragActuator`

No module here imports scrcpy, ADB, E04 or OpenCV at package import time
(OpenCV is imported only by :mod:`petit.orientation.motion`).
"""
from .actuator import (DragActuator, VirtualDragActuator, VirtualDragConfig,
                       validate_command)
from .controller import OrientationConfig, OrientationController
from .types import (ActionPhase, ActionTimeline, AlignmentEvidence,
                    CameraMotionEstimate, DragCommand, DragExecutionResult,
                    DragStatus, MotionStatus, OrientationAction,
                    OrientationDecision, OrientationState, P14Handoff,
                    ResponseAdmission, VisualSpace, aim_roi)

_MOTION_EXPORTS = frozenset({
    "CameraMotionConfig", "estimate_camera_motion", "motion_summary",
    "shift_frame",
})


def __getattr__(name: str):
    # OpenCV is imported only when the motion helpers are actually used, so a
    # stdlib-only consumer (controller/tracker test, Android contract check)
    # does not pay for it.
    if name in _MOTION_EXPORTS:
        from . import motion as _motion
        return getattr(_motion, name)
    raise AttributeError(name)


__all__ = [
    "ActionPhase", "ActionTimeline", "AlignmentEvidence",
    "CameraMotionConfig", "CameraMotionEstimate",
    "DragActuator", "DragCommand", "DragExecutionResult", "DragStatus",
    "MotionStatus", "OrientationAction", "OrientationConfig",
    "OrientationController", "OrientationDecision", "OrientationState",
    "P14Handoff", "ResponseAdmission", "VirtualDragActuator",
    "VirtualDragConfig", "VisualSpace",
    "aim_roi", "estimate_camera_motion", "motion_summary", "shift_frame",
    "validate_command",
]