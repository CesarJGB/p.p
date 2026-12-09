"""P14.1 — reticle recognition, visual error and autonomous fine aiming.

Public surface:

* :class:`~petit.aiming.reticle.ReticleRecognizer`
* :func:`~petit.aiming.relation.compute_relation`
* :class:`~petit.aiming.controller.AimController`
* :class:`~petit.aiming.joystick.JoystickConfig`
* :class:`~petit.aiming.coordinator.AimCoordinator`

No module here opens a device, scrcpy or ADB.  OpenCV/ONNX are imported only by
the reticle recogniser when it is instantiated.
"""
from .controller import AimConfig, AimController
from .joystick import (JoystickConfig, JoystickInput, JoystickMode,
                       TrajectoryStrategy, build_trajectory,
                       trajectory_from_error)
from .relation import RelationConfig, choose_aim_point, compute_relation
from .reticle import ReticleConfig, ReticleRecognizer
from .types import (AimAction, AimCorrection, AimDecision, AimHandoff,
                    AimRelation, AimState, AimTimeline, ApproachPolicy,
                    LaunchReadiness, ReticleObservation, ReticleState,
                    ReticleType)

__all__ = [
    "AimAction", "AimConfig", "AimController", "AimCorrection", "AimDecision",
    "AimHandoff", "AimRelation", "AimState", "AimTimeline", "ApproachPolicy",
    "JoystickConfig", "JoystickInput", "JoystickMode", "LaunchReadiness",
    "RelationConfig", "ReticleConfig", "ReticleObservation",
    "ReticleRecognizer", "ReticleState", "ReticleType", "TrajectoryStrategy",
    "build_trajectory", "choose_aim_point", "compute_relation",
    "trajectory_from_error",
]
