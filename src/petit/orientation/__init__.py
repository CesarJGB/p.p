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
from .motion import (CameraMotionConfig, estimate_camera_motion,
                     motion_summary, shift_frame)
from .types import (AlignmentEvidence, CameraMotionEstimate, DragCommand,
                    DragExecutionResult, DragStatus, MotionStatus,
                    OrientationAction, OrientationDecision, OrientationState,
                    P14Handoff, VisualSpace, aim_roi)

__all__ = [
    "AlignmentEvidence", "CameraMotionConfig", "CameraMotionEstimate",
    "DragActuator", "DragCommand", "DragExecutionResult", "DragStatus",
    "MotionStatus", "OrientationAction", "OrientationConfig",
    "OrientationController", "OrientationDecision", "OrientationState",
    "P14Handoff", "VirtualDragActuator", "VirtualDragConfig", "VisualSpace",
    "aim_roi", "estimate_camera_motion", "motion_summary", "shift_frame",
    "validate_command",
]