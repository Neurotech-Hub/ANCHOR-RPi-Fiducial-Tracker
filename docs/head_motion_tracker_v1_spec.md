# Head Motion Fiducial Tracking System — Software & System Specification

**Project status:** v1 specification  
**Target platform:** Raspberry Pi 5  
**Primary camera:** Arducam OV5647 5 MP Day/Night CSI camera with automatic IR-cut switching, M12 lens, and dual IR illuminators  
**Primary use:** Research/prototyping system for detecting small patient head movements using a rigid head-mounted fiducial array  
**Target tracking rate:** 20–30 Hz  
**Engineering sensitivity target:** 0.5 mm combined effective head motion  
**Primary implementation language:** Python  
**Version control:** Git

---

## 1. Purpose

Build a Raspberry Pi 5 application that tracks small head movements using five retroreflective/bright fiducial spheres attached to a rigid headband.

The camera will be fixed during a tracking session and positioned so that at least four of the five fiducials are normally visible. The system will:

1. Acquire CSI camera images under IR illumination.
2. Detect reflective fiducial blobs.
3. Associate image blobs with known physical fiducials.
4. Estimate the rigid 6-DOF pose of the headgear from the known fiducial geometry.
5. Establish the patient's pose at the start of tracking as the session baseline.
6. Calculate relative translation, rotation, and a combined motion metric.
7. Display diagnostic information to the provider.
8. Display a simple low-latency positional target to the patient.
9. Log pose and quality data without recording video.

The initial system is a research prototype and must not be represented as a validated clinical motion-monitoring device.

---

# 2. Design Principles

The architecture should optimize for:

- **Measurement integrity before UI sophistication.**
- **Low latency without coupling tracking performance to web/video delivery.**
- **Known fiducial geometry rather than simple image-plane blob displacement.**
- **Graceful degradation when individual fiducials are temporarily occluded.**
- **Explicit tracking confidence and failure states.**
- **Reproducible camera and headgear calibration.**
- **Simple provider workflow.**
- **Modular replacement of camera, detector, filter, UI, or sensor-fusion components later.**
- **No dependency on cloud services or Internet connectivity.**
- **A git-tracked, testable codebase suitable for iterative research development.**

The real-time tracking loop must remain server-side on the Raspberry Pi. Browser clients are visualization/control endpoints, not part of the measurement loop.

---

# 3. V1 Scope

## 3.1 Required

V1 must support:

- Raspberry Pi 5.
- CSI-connected OV5647 camera through Picamera2/libcamera.
- IR-illuminated tracking.
- Five known physical fiducials mounted rigidly to a headband.
- Detection of bright approximately circular image blobs.
- Manual/semi-automatic marker identification during session setup.
- Re-association of markers automatically after tracking starts.
- Pose estimation from four or more visible markers.
- Relative 6-DOF pose from an initial baseline.
- 20–30 Hz tracking target.
- Provider web interface.
- Patient web interface.
- Local HDMI use through a browser.
- Network use from another browser on the same LAN.
- WebSocket delivery of tracking state.
- Provider video preview with marker overlays.
- Patient 2-D movement target.
- CSV pose logging.
- JSON session metadata.
- Camera calibration utility/workflow.
- Configurable headgear geometry.
- Tracking confidence / reprojection error reporting.
- Explicit `LOST` behavior when insufficient reliable observations exist.
- Unit tests for geometry and pose estimation.
- Synthetic tracking tests independent of camera hardware.

## 3.2 Explicit V1 Non-Goals

Do **not** make the following prerequisites for v1:

- Fully automatic identification of the five fiducials from arbitrary initial orientation.
- AprilTag detection.
- IMU integration.
- Multiple cameras.
- Video recording.
- Cloud storage.
- Patient-identifying information.
- Authentication/user management.
- Clinical workflow integration.
- Scanner integration.
- DICOM integration.
- Automatic modality-specific safety controls.
- Accurate anatomical registration to a radiological target.
- Arbitrary patient/screen orientation calibration.
- WebRTC video.
- Native iOS/Android applications.
- AI/ML-based blob detection.

These may be added after the core optical tracking performance is validated.

---

# 4. Assumptions

## 4.1 Hardware Assumptions

1. The Raspberry Pi 5 remains stationary during an active tracking session.
2. The camera is rigidly fixed to the Pi/cart or to another stable structure.
3. The cart may be moved and the camera may be reoriented **between sessions**.
4. The camera is positioned such that the fiducial constellation occupies a substantial portion of the frame.
5. The camera does not need to occupy the same global position or orientation from session to session.
6. The M12 lens/focus is fixed after optical setup.
7. The camera intrinsics remain valid unless the lens, focus, sensor mode, or mechanical camera configuration changes.
8. Tracking occurs in the camera's IR-sensitive/night configuration.
9. Integrated or colocated IR illuminators provide strong contrast between fiducials and background.
10. The system is not assumed to be MRI-safe, radiation-qualified, or otherwise suitable for placement in a clinical scanner environment without separate engineering validation.

## 4.2 Fiducial Assumptions

1. Five fiducials are mounted rigidly on reusable headgear.
2. Fiducial center coordinates are known in millimeters in a defined headgear coordinate system.
3. Fiducial layout is intentionally asymmetric.
4. Fiducials should be non-coplanar when practical.
5. Four fiducials should normally remain simultaneously visible.
6. Individual markers may become temporarily occluded.
7. Previously occluded markers may enter the image during tracking.
8. Motion between consecutive frames is small.
9. Fiducial projections should not normally overlap during session initialization.
10. Fiducials are sufficiently separated in image space to support stable association.
11. Headgear itself must be sufficiently rigid that fiducial motion relative to the skull is below the desired system sensitivity.

## 4.3 Patient/Display Assumptions

For v1:

1. Patient head orientation relative to the headgear is repeatable.
2. Patient-facing screen orientation relative to the patient is known and repeatable.
3. Patient feedback is two-dimensional.
4. A configurable fixed mapping from the headgear coordinate system to patient-screen axes is acceptable.
5. The patient interface does not need video.
6. Provider and patient interfaces may be displayed:
   - on separate network clients,
   - on separate local displays,
   - or locally on the Pi during development.

## 4.4 Performance Assumptions

- Target pose update rate: **20–30 Hz**.
- Engineering movement sensitivity goal: **0.5 mm**.
- Motion is predominantly slow drift and small corrective movement rather than high-speed head motion.
- OV5647 rolling shutter is acceptable for v1 but must be characterized.
- Video preview latency may exceed pose-display latency.
- Pose delivery must not wait for video compression/transmission.

---

# 5. Coordinate Systems

The software must explicitly define coordinate frames rather than relying on image directions.

## 5.1 Headgear Frame `H`

The physical fiducial centers are defined in millimeters:

```yaml
markers:
  1: [x1, y1, z1]
  2: [x2, y2, z2]
  3: [x3, y3, z3]
  4: [x4, y4, z4]
  5: [x5, y5, z5]
```

The origin and axes should be deliberately defined in CAD.

Recommended convention:

- `+X_H`: patient's right
- `+Y_H`: toward top/superior direction
- `+Z_H`: outward from the face/headband as appropriate

The exact convention may be changed, but it must be documented and remain stable.

## 5.2 Camera Frame `C`

Use the OpenCV camera convention associated with the calibrated camera model.

Pose estimation returns the rigid transform:

\[
T_{C \leftarrow H}(t)
\]

mapping headgear coordinates into the camera coordinate frame at time `t`.

## 5.3 Baseline Head Frame `H0`

At `Start Tracking`, estimate a stable baseline transform:

\[
T_0 = T_{C \leftarrow H}(t_0)
\]

Subsequent motion is calculated relative to this initial pose.

The relative rigid transform should be calculated consistently, e.g.:

\[
T_{rel}(t) = T_0^{-1}T_t
\]

or the mathematically equivalent convention chosen by the implementation.

The codebase must contain tests confirming the sign and frame interpretation of translations and rotations.

## 5.4 Patient Display Frame `P`

The patient interface uses two axes:

- `X_P`: screen horizontal
- `Y_P`: screen vertical

For v1, define a static configuration mapping from headgear-relative motion into patient-display axes.

Do **not** assume camera image X/Y correspond to patient screen X/Y because the camera/cart may be reoriented between sessions.

---

# 6. Fiducial Hardware Geometry

The optical system should use the fiducials as known 3-D control points.

## 6.1 Layout Recommendations

The five fiducials should:

- form an asymmetric constellation,
- cover a large projected image area,
- avoid near-collinearity,
- avoid a perfectly planar arrangement if headgear geometry allows,
- remain spatially rigid,
- be distinguishable by their expected geometric relationship rather than physical appearance alone.

Example conceptual arrangement only:

```text
             ● 1

      ● 2             ● 3

             ● 4

                         ● 5
```

Actual coordinates must come from CAD or physical metrology.

## 6.2 Marker Size

Marker diameter should be selected so that, at normal working distance:

- the blob is comfortably larger than image noise,
- centroid estimation has many pixels,
- markers remain separated,
- saturation does not create excessive bloom.

A useful initial optical design goal is approximately **10–30 pixels across each fiducial** in the tracking image, but this is an engineering starting point rather than a hard requirement.

## 6.3 Geometry File

Store each headgear definition separately:

```text
config/headgear/
    headband_v1.yaml
    headband_v2.yaml
```

Example:

```yaml
name: headband_v1
units: mm
coordinate_convention:
  x: patient_right
  y: superior
  z: anterior
markers:
  - id: 1
    position: [-52.4, 28.1, 8.5]
  - id: 2
    position: [-38.2, -31.5, 4.2]
  - id: 3
    position: [43.8, -27.3, 10.4]
  - id: 4
    position: [2.1, -45.0, 21.0]
  - id: 5
    position: [59.4, 15.2, -1.8]
feedback_reference_point: [0.0, 0.0, -50.0]
motion_envelope_radius_mm: 100.0
```

Headgear geometry should be git-tracked because it defines measurement scale.

---

# 7. Camera Configuration

## 7.1 Software Stack

Use the modern Raspberry Pi camera stack:

- Raspberry Pi OS 64-bit
- libcamera/rpicam camera stack
- Picamera2 Python API
- OpenCV
- NumPy

Do not use the legacy `raspistill`, `raspivid`, or original `picamera` stack.

Picamera2 should preferably be installed using Raspberry Pi OS packages, with the application virtual environment configured to access system packages if necessary.

## 7.2 Initial Capture Mode

Start with:

- approximately `1920 × 1080`
- `30 fps`
- grayscale/luminance processing

The exact supported sensor mode must be queried on the actual camera/Pi rather than assumed from software constants.

Provide a diagnostic command/script that reports:

- detected camera model,
- available sensor modes,
- selected resolution,
- actual FPS,
- exposure,
- analogue gain,
- frame duration.

If 1080p cropping harms geometry/FOV, benchmark an alternate mode.

## 7.3 Exposure

Provider setup must permit adjustment of at least:

- exposure time,
- analogue gain,
- blob threshold.

Preferred workflow:

1. Provider places camera.
2. IR tracking mode is active.
3. Exposure/gain is adjusted until markers are bright and clean.
4. Tracking threshold is adjusted.
5. Exposure and gain are locked.
6. Tracking begins.

Do not allow automatic exposure changes during active quantitative tracking unless explicitly tested.

## 7.4 IR-Cut Behavior

The Arducam hardware may switch its IR-cut filter automatically according to illumination.

Because optical state changes can affect focus, brightness, and calibration:

- calibration must be performed in the same optical/IR state used for tracking,
- tracking should not intentionally cross the day/night switching threshold,
- a sudden major image-statistics change should generate a provider warning,
- if hardware control of the IR-cut state is later available, explicit software control is preferred.

---

# 8. Camera Calibration

Accurate camera calibration is required for metric pose estimation.

## 8.1 Calibration Conditions

Calibrate using:

- the exact camera,
- exact M12 lens,
- fixed focus position,
- intended sensor mode/resolution,
- intended IR-cut state,
- approximately the intended working distance.

Because visible and IR optical behavior may differ, perform calibration under the actual tracking optical state.

## 8.2 Calibration Target

Use a well-measured:

- checkerboard, or preferably
- ChArUco target.

Capture calibration images spanning:

- center and corners of image,
- multiple orientations,
- modest range of distances,
- full useful field of view.

## 8.3 Stored Calibration

Device-specific calibration should be stored outside the git-tracked source tree by default.

Example:

```text
var/calibration/camera.json
```

Schema:

```json
{
  "camera_model": "OV5647",
  "resolution": [1920, 1080],
  "camera_matrix": [[0,0,0],[0,0,0],[0,0,1]],
  "distortion_coefficients": [],
  "rms_reprojection_error_px": 0.0,
  "date": "ISO-8601",
  "notes": "IR mode, lens locked"
}
```

Include a sample schema/example in git.

## 8.4 Calibration Validation

The calibration utility should report:

- RMS reprojection error,
- per-view error,
- image coverage,
- calibration resolution,
- number of accepted views.

A poor calibration must not silently proceed into quantitative tracking.

---

# 9. Software Architecture

## 9.1 High-Level Architecture

```mermaid
flowchart LR
    CAM[CSI Camera / Picamera2] --> CAP[Capture Worker]
    CAP --> DET[Blob Detector]
    DET --> ASSOC[Marker Association]
    ASSOC --> POSE[Pose Estimator]
    POSE --> FILTER[Pose Filter]
    FILTER --> METRIC[Motion Metrics]
    METRIC --> STATE[Shared Tracking State]

    STATE --> LOG[Session Logger]
    STATE --> WS[WebSocket Publisher]
    STATE --> OVERLAY[Provider Overlay Renderer]

    OVERLAY --> VIDEO[MJPEG Provider Stream]
    WS --> PROVIDER[Provider Browser]
    WS --> PATIENT[Patient Browser]
    VIDEO --> PROVIDER
```

## 9.2 Isolation Requirements

The following must not block camera processing:

- provider browser disconnection,
- patient browser disconnection,
- MJPEG encoding/transmission,
- CSV writes,
- slow network client.

Use bounded queues or latest-value state where appropriate.

If consumers fall behind, old UI/video frames should be dropped rather than accumulating latency.

## 9.3 Recommended Concurrency

V1 may use:

- one Python process,
- camera/tracking worker thread,
- FastAPI/async web server,
- thread-safe latest-state container,
- background logging queue.

If profiling later shows OpenCV or encoding interference, tracking may be moved into a separate process without changing public interfaces.

---

# 10. Tracking State Machine

Use explicit states.

```text
IDLE
  ↓
SETUP
  ↓
READY
  ↓
BASELINING
  ↓
TRACKING_GOOD
  ↕
TRACKING_DEGRADED
  ↓
LOST
  ↓
STOPPED
```

Suggested definitions:

### `IDLE`
Camera available but session not configured.

### `SETUP`
Provider adjusts camera, exposure, threshold, and marker selection.

### `READY`
At least four correctly identified markers are available and pose solution passes quality checks.

### `BASELINING`
Collect approximately 0.5–1.0 s of stable pose data to define the zero position.

### `TRACKING_GOOD`
At least four valid markers and pose quality is within thresholds.

### `TRACKING_DEGRADED`
Tracking continues but quality has deteriorated, e.g.:

- high reprojection error,
- marker count changing,
- uncertain association,
- temporary 3-marker predictive state.

Degraded data must be clearly identified in logs and UI.

### `LOST`
A trustworthy quantitative pose cannot be produced.

Typical triggers:

- fewer than four reliable correspondences for longer than configured grace period,
- excessive reprojection error,
- implausible frame-to-frame motion,
- ambiguous association,
- camera failure.

### `STOPPED`
Session completed and logging closed.

---

# 11. Blob Detection Pipeline

## 11.1 Input

Process a luminance/grayscale image.

Do not require RGB color information for v1.

## 11.2 Pipeline

Recommended initial detector:

```text
grayscale frame
    ↓
optional mild blur
    ↓
brightness threshold
    ↓
optional morphology
    ↓
connected components / contours
    ↓
candidate feature extraction
    ↓
area filtering
    ↓
shape filtering
    ↓
candidate centroid
```

For each candidate calculate:

- centroid `(u, v)`,
- area,
- bounding box,
- equivalent diameter,
- mean intensity,
- peak intensity,
- circularity,
- aspect ratio.

## 11.3 Candidate Filters

Configurable parameters:

```yaml
detector:
  threshold: 220
  min_area_px: 25
  max_area_px: 2000
  min_circularity: 0.65
  max_aspect_ratio: 1.5
  morphology_kernel: 0
```

Exact defaults must be tuned on hardware.

## 11.4 Centroid Estimation

Initial implementation may use contour/image moments.

The detector should be modular so that subpixel centroid estimation can later be added.

Potential future centroid refinements:

- intensity-weighted centroid,
- 2-D Gaussian fit,
- circle/ellipse fit,
- unsaturated edge fit.

Log candidate blob size/intensity during development to identify saturation-related centroid bias.

---

# 12. Initial Fiducial Assignment

V1 should use assisted manual initialization rather than requiring robust automatic constellation recognition.

## 12.1 Workflow

1. Detect all candidate blobs.
2. Overlay candidates in provider video.
3. Provider enters marker-assignment mode.
4. Provider assigns at least four visible candidates to known marker IDs.
5. Software calculates an initial pose.
6. Project all five known markers into the image using that pose.
7. Show observed and expected positions.
8. Provider starts tracking once pose quality is acceptable.

## 12.2 Interaction

Provider may assign markers by:

- selecting marker ID then clicking candidate,
- clicking candidates in a predefined order,
- or dragging labels.

Do not require exact clicking on raw pixels. Snap clicks to the nearest detected candidate within a configurable radius.

## 12.3 Markers Not Visible at Initialization

This must be supported.

If marker 5 is not visible initially but markers 1–4 are identified:

- estimate pose from 1–4,
- project the expected position of marker 5,
- automatically acquire marker 5 later when a matching candidate appears near its predicted location.

---

# 13. Marker Association During Tracking

Once a pose estimate exists, marker identity should be predicted geometrically.

## 13.1 Prediction

For each known 3-D fiducial:

1. Use previous filtered or raw pose.
2. Project the marker into image space using camera intrinsics.
3. Generate an expected pixel location.

## 13.2 Candidate Matching

Construct candidate costs using:

- pixel distance from predicted location,
- expected blob size,
- blob brightness,
- circularity,
- temporal consistency.

Because there are only five markers, use a simple deterministic small-N assignment method. Avoid introducing a heavy dependency solely for assignment.

## 13.3 Gating

Reject assignments beyond configurable limits:

```yaml
association:
  max_distance_px: 40
  max_radius_change_fraction: 0.5
```

Gates may scale with estimated inter-frame motion and confidence.

## 13.4 Reacquisition

A marker that disappears:

- remains in the 3-D model,
- continues to have a predicted 2-D position,
- can automatically rejoin once a valid candidate appears in its gate.

## 13.5 Blob Collision

If two expected markers correspond to one merged component:

- do not invent two centroids,
- mark the relevant observations ambiguous,
- enter degraded/lost state if fewer than four other valid observations remain.

Future work may split merged blobs, but v1 should fail explicitly.

---

# 14. Pose Estimation

## 14.1 Normal Case

With four or five reliable 2-D ↔ 3-D correspondences:

- use OpenCV PnP pose estimation,
- provide previous pose as an initial guess when appropriate,
- calculate reprojected marker positions,
- calculate per-marker and RMS reprojection error.

## 14.2 Outlier Handling

With five markers:

1. Solve using all valid markers.
2. Calculate reprojection residuals.
3. If one observation is an obvious outlier:
   - remove the worst point,
   - resolve with the remaining four,
   - compare solution quality.
4. Do not remove multiple observations and still claim a normal four-point solution unless enough independent constraints remain.

## 14.3 Three Visible Markers

Three-marker operation is **not** considered fully valid quantitative tracking in v1.

When only three markers are visible:

- continue predicting marker locations from the previous motion state for a short configurable grace period,
- optionally produce a `DEGRADED` estimate using strong temporal prior,
- mark the sample invalid for strict motion-threshold decisions,
- attempt rapid reacquisition.

If a fourth marker does not return within the grace period, enter `LOST`.

This can be upgraded later with validated constrained estimation.

## 14.4 Quality Checks

Reject or degrade pose based on:

- marker count,
- RMS reprojection error,
- maximum per-marker reprojection error,
- implausible position jump,
- implausible angular jump,
- excessive residual increase from previous frames,
- geometric degeneracy.

---

# 15. Baseline / Zeroing

`Start Tracking` establishes the patient's initial pose as zero.

## 15.1 Baseline Procedure

1. Require `READY`.
2. Enter `BASELINING`.
3. Collect approximately 15–30 valid frames.
4. Reject obvious outliers.
5. Verify patient/head is sufficiently stable.
6. Average translation.
7. Average rotation using a valid rotation representation.
8. Save baseline transform.
9. Set relative motion to zero.
10. Enter `TRACKING_GOOD`.

## 15.2 Re-Zero

Provider should have a `Re-zero` action.

Re-zero should:

- require confirmation if a session is active,
- create an event in the session log,
- retain the same session unless provider chooses a new session.

---

# 16. Filtering

Filtering must improve display stability without hiding clinically/experimentally meaningful movement.

## 16.1 Requirements

Maintain:

- raw pose,
- filtered pose,
- raw combined motion,
- filtered combined motion.

Both raw and filtered values should be logged.

## 16.2 V1 Filter

Implement a configurable low-latency filter.

Acceptable v1 options:

- One Euro filter, or
- low-order exponential/alpha-beta filtering.

The filter must be independently configurable for:

- translation,
- rotation,
- patient display.

Do not filter image frames for temporal smoothing.

## 16.3 Safety Against Excessive Lag

Configuration should expose a meaningful parameter rather than arbitrary internal coefficients.

Provider/developer debug UI should show raw versus filtered motion.

---

# 17. Motion Metrics

The software must preserve complete 6-DOF motion while also reporting a single combined displacement metric.

## 17.1 Raw Relative Pose

Report:

- `dx_mm`
- `dy_mm`
- `dz_mm`
- `roll_deg`
- `pitch_deg`
- `yaw_deg`

These should be relative to the baseline headgear frame, not camera image axes.

## 17.2 Combined Metric

Do **not** directly add millimeters and degrees.

Instead define one or more virtual points fixed to the head/headgear and determine how far those physical points move under the relative rigid transform.

Recommended v1 metric:

### Effective maximum displacement

Define a configurable virtual head envelope around the headgear origin.

Example reference points:

```text
(+R, 0, 0)
(-R, 0, 0)
(0, +R, 0)
(0, -R, 0)
(0, 0, +R)
(0, 0, -R)
```

with default engineering radius:

```yaml
motion:
  envelope_radius_mm: 100.0
```

For each reference point `p_i`, calculate:

\[
d_i = \|T_{rel}p_i - p_i\|
\]

Then:

\[
d_{effective} = \max_i d_i
\]

This converts translation and rotation into one physically interpretable displacement in millimeters.

The exact envelope/reference points may later be replaced with a more anatomically relevant target volume.

## 17.3 Interpretation

The v1 combined metric is an **engineering proxy**, not a validated measure of displacement at a particular anatomical or radiological target.

---

# 18. Patient Feedback Metric

The patient should receive an intuitive 2-D cue, not all 6 DOF.

## 18.1 Feedback Reference Point

Define a configurable 3-D point in the headgear coordinate system:

```yaml
feedback:
  reference_point_mm: [0, 0, -50]
```

Calculate displacement of that point from baseline under the relative rigid transform.

Map this displacement into the configured patient display axes.

This naturally allows both translation and rotation to contribute to the displayed dot motion.

## 18.2 Patient Screen Mapping

Config:

```yaml
feedback:
  x_axis: [1, 0, 0]
  y_axis: [0, 1, 0]
  mm_to_screen_scale: 20
  invert_x: false
  invert_y: false
  deadband_mm: 0.0
  max_display_mm: 5.0
```

The actual orientation should be selected once physical screen placement is finalized.

## 18.3 Display Behavior

Patient view should contain:

- fixed home target at center,
- moving current-position dot,
- optional boundary circle,
- optional state indicator.

Avoid:

- text-heavy interface,
- provider/debug information,
- live camera video,
- unnecessary animation.

Example:

```text
┌──────────────────────────┐
│                          │
│            +             │
│                          │
│              ●           │
│                          │
└──────────────────────────┘
```

When tracking is lost:

- freeze or hide the moving dot,
- display a neutral visual state,
- never continue showing stale movement as if live.

---

# 19. Provider Interface

Route:

```text
/provider
```

## 19.1 Main Display

Provider view should show:

- live camera image,
- detected candidate blobs,
- assigned marker IDs,
- projected marker locations,
- marker residual vectors optionally,
- FPS,
- visible marker count,
- tracking state,
- reprojection error,
- current 6-DOF pose,
- combined effective displacement,
- tracking confidence.

## 19.2 Controls

Setup controls:

- exposure,
- gain,
- blob threshold,
- minimum area,
- maximum area,
- circularity threshold,
- show candidates,
- show projected points,
- marker assignment,
- camera mode diagnostics.

Session controls:

- `Start Tracking`
- `Stop Tracking`
- `Re-zero`
- `Reset Tracking`
- `Save/Apply Configuration`

## 19.3 Tracking Mode UI

When tracking starts:

- collapse most setup controls,
- emphasize tracking state and combined motion,
- leave essential actions visible,
- prevent accidental camera/exposure changes where practical.

## 19.4 Suggested Layout

```text
┌────────────────────────────────────────────────────────┐
│ HEAD MOTION TRACKER       TRACKING GOOD      29.7 FPS  │
├───────────────────────────────────────┬────────────────┤
│                                       │ Markers 5/5    │
│             VIDEO                     │ RMS 0.22 px    │
│                                       │                │
│       ①                 ③             │ X +0.13 mm     │
│                                       │ Y -0.27 mm     │
│              ④                        │ Z +0.08 mm     │
│    ②                         ⑤        │                │
│                                       │ Roll  +0.04°   │
│                                       │ Pitch -0.09°   │
│                                       │ Yaw   +0.02°   │
│                                       │                │
│                                       │ Motion 0.31 mm │
├───────────────────────────────────────┴────────────────┤
│ [STOP] [RE-ZERO] [DEBUG]                              │
└────────────────────────────────────────────────────────┘
```

---

# 20. Web Architecture

## 20.1 Framework

Use:

- FastAPI backend
- WebSockets for pose/state
- static HTML/CSS/JavaScript or lightweight TypeScript frontend

A large SPA framework is not required for v1.

## 20.2 Separation of Channels

### Pose/state channel

WebSocket:

```text
/ws/tracking
```

Publish latest state at approximately camera processing rate.

### Provider video channel

Initial implementation:

```text
/stream/provider.mjpg
```

MJPEG is acceptable for setup/diagnostic preview.

Video streaming must not participate in patient-feedback timing.

## 20.3 Browser Latency

Patient browser should:

- consume latest WebSocket state,
- update the dot using `requestAnimationFrame`,
- discard superseded samples,
- never queue delayed positions,
- indicate loss of live updates if packet age exceeds threshold.

## 20.4 Local HDMI

The same web app must work locally:

```text
http://127.0.0.1:8000/provider
http://127.0.0.1:8000/patient
```

This allows Chromium kiosk mode over HDMI without a separate display application.

## 20.5 Network Access

V1:

- bind to configurable interface, normally `0.0.0.0`,
- support provider/patient browsers on the same LAN.

Future:

- Raspberry Pi-hosted Wi-Fi access point,
- mDNS name such as `headtrack.local`,
- network setup UI.

---

# 21. WebSocket Data Contract

Example packet:

```json
{
  "schema_version": 1,
  "session_id": "2026-08-28T09-15-32Z_ab12",
  "frame_id": 12842,
  "timestamp_monotonic_s": 4832.238,
  "tracking_state": "TRACKING_GOOD",
  "markers_visible": [1, 2, 3, 4, 5],
  "marker_count": 5,
  "reprojection_rms_px": 0.22,
  "confidence": 0.97,
  "raw_pose": {
    "x_mm": 0.13,
    "y_mm": -0.27,
    "z_mm": 0.08,
    "roll_deg": 0.04,
    "pitch_deg": -0.09,
    "yaw_deg": 0.02
  },
  "filtered_pose": {
    "x_mm": 0.12,
    "y_mm": -0.25,
    "z_mm": 0.08,
    "roll_deg": 0.03,
    "pitch_deg": -0.08,
    "yaw_deg": 0.02
  },
  "effective_motion_mm": 0.31,
  "patient_feedback": {
    "x_mm": 0.18,
    "y_mm": -0.29
  }
}
```

The schema must be versioned from the start.

---

# 22. HTTP API

Suggested v1 endpoints:

```text
GET  /provider
GET  /patient
GET  /api/status
GET  /api/config
PUT  /api/config

GET  /api/camera/status
PUT  /api/camera/controls

GET  /api/markers
POST /api/markers/assign
POST /api/markers/clear

POST /api/tracking/prepare
POST /api/tracking/start
POST /api/tracking/stop
POST /api/tracking/rezero
POST /api/tracking/reset

GET  /api/sessions
GET  /api/sessions/{session_id}

WS   /ws/tracking
GET  /stream/provider.mjpg
```

Keep measurement logic inside service classes, not route handlers.

---

# 23. Data Logging

Do not record video in v1.

## 23.1 Session Directory

Each session:

```text
data/sessions/<session_id>/
    metadata.json
    tracking.csv
    events.jsonl
```

Runtime session data should not be committed to git.

## 23.2 Tracking CSV

Recommended columns:

```text
utc_time
monotonic_s
frame_id
tracking_state
marker_count
visible_marker_ids
reprojection_rms_px
confidence
raw_x_mm
raw_y_mm
raw_z_mm
raw_roll_deg
raw_pitch_deg
raw_yaw_deg
filtered_x_mm
filtered_y_mm
filtered_z_mm
filtered_roll_deg
filtered_pitch_deg
filtered_yaw_deg
effective_motion_mm
patient_x_mm
patient_y_mm
exposure_us
analogue_gain
processing_time_ms
```

## 23.3 Session Metadata

Include:

- session ID,
- session start/end UTC,
- software version,
- git commit hash if available,
- Raspberry Pi model,
- OS version,
- camera model,
- image resolution,
- target FPS,
- calibration file checksum,
- headgear geometry file/checksum,
- detector configuration,
- filter configuration,
- patient mapping configuration,
- baseline quality metrics.

Do not include patient name, MRN, DOB, or other PHI in v1.

## 23.4 Events

`events.jsonl` examples:

- tracking started,
- marker lost,
- marker reacquired,
- degraded tracking,
- tracking lost,
- re-zero,
- configuration changed,
- session stopped.

---

# 24. Confidence

Confidence should be a transparent engineering quality indicator rather than an opaque ML-style score.

Inputs may include:

- number of markers,
- reprojection RMS,
- maximum residual,
- temporal consistency,
- association margin,
- image candidate quality.

The UI may expose a normalized `0–1` score, but the underlying raw quality metrics must also be available and logged.

Avoid making threshold decisions solely on the normalized confidence number.

---

# 25. Performance and Latency

## 25.1 Required Measurement Loop

Goal:

```text
capture → detect → associate → pose → filter → publish
```

at **20–30 updates/s**.

## 25.2 Timing Instrumentation

Record per-frame:

- capture timestamp,
- detector duration,
- association duration,
- pose duration,
- total processing duration.

Provider debug mode should show:

- input FPS,
- processed FPS,
- dropped frames,
- processing ms/frame,
- WebSocket update rate.

## 25.3 Queue Policy

Real-time systems should prefer freshness over completeness.

- Camera/tracking: process newest available frame.
- Video: drop stale frames.
- WebSocket: publish latest state.
- Logger: buffered queue, but bounded and monitored.

Never allow slow video/network delivery to cause seconds of accumulated feedback latency.

---

# 26. Proposed Repository Structure

```text
head-motion-tracker/
├── README.md
├── pyproject.toml
├── .gitignore
├── .editorconfig
├── Makefile
│
├── src/
│   └── headtrack/
│       ├── __init__.py
│       ├── main.py
│       ├── config.py
│       ├── models.py
│       │
│       ├── camera/
│       │   ├── capture.py
│       │   ├── controls.py
│       │   └── diagnostics.py
│       │
│       ├── vision/
│       │   ├── detector.py
│       │   ├── association.py
│       │   ├── pose.py
│       │   ├── filtering.py
│       │   └── metrics.py
│       │
│       ├── tracking/
│       │   ├── engine.py
│       │   ├── state_machine.py
│       │   └── baseline.py
│       │
│       ├── logging/
│       │   ├── session.py
│       │   └── schemas.py
│       │
│       └── web/
│           ├── app.py
│           ├── routes.py
│           ├── websocket.py
│           └── video.py
│
├── web/
│   ├── provider/
│   │   ├── index.html
│   │   ├── provider.js
│   │   └── provider.css
│   ├── patient/
│   │   ├── index.html
│   │   ├── patient.js
│   │   └── patient.css
│   └── shared/
│       └── common.js
│
├── config/
│   ├── default.yaml
│   ├── calibration.example.json
│   └── headgear/
│       └── headband_v1.yaml
│
├── scripts/
│   ├── install_pi.sh
│   ├── camera_diagnostics.py
│   ├── calibrate_camera.py
│   ├── test_blob_detection.py
│   └── benchmark_tracking.py
│
├── tests/
│   ├── test_projection.py
│   ├── test_pose.py
│   ├── test_association.py
│   ├── test_metrics.py
│   ├── test_state_machine.py
│   └── fixtures/
│
├── docs/
│   ├── coordinate_systems.md
│   ├── calibration.md
│   ├── validation.md
│   └── deployment.md
│
└── var/                 # gitignored
    ├── calibration/
    ├── sessions/
    └── logs/
```

---

# 27. Configuration

Use a human-readable config file.

Suggested top-level sections:

```yaml
camera:
  width: 1920
  height: 1080
  fps: 30
  exposure_us: null
  analogue_gain: null

detector:
  threshold: 220
  min_area_px: 25
  max_area_px: 2000
  min_circularity: 0.65

association:
  max_distance_px: 40

pose:
  max_reprojection_rms_px: 2.0
  max_jump_mm: 10.0
  max_jump_deg: 5.0

tracking:
  min_markers: 4
  lost_grace_frames: 5
  baseline_frames: 20

filter:
  enabled: true
  type: one_euro

motion:
  envelope_radius_mm: 100.0

feedback:
  reference_point_mm: [0, 0, -50]
  x_axis: [1, 0, 0]
  y_axis: [0, 1, 0]
  max_display_mm: 5.0

web:
  host: 0.0.0.0
  port: 8000

logging:
  enabled: true
```

Treat values above as placeholders until hardware testing.

---

# 28. Installation / Deployment

## 28.1 Raspberry Pi OS

Use a current supported 64-bit Raspberry Pi OS release.

Camera stack should use Picamera2/libcamera/rpicam.

## 28.2 Python Environment

Picamera2 is preferably installed through Raspberry Pi OS packages.

Create the application virtual environment in a way that can access system-installed Picamera2/OpenCV if used.

Application-managed dependencies may include:

- FastAPI
- Uvicorn
- WebSockets support
- PyYAML
- Pydantic
- other lightweight utility packages as needed

Avoid unnecessary large dependencies.

## 28.3 System Service

After development stabilizes, provide a `systemd` unit that:

- starts after camera/network initialization,
- launches the FastAPI application,
- restarts on failure,
- writes logs to journal and/or `var/logs`.

## 28.4 Kiosk Mode

Optional deployment script should launch Chromium to:

```text
http://127.0.0.1:8000/provider
```

or:

```text
http://127.0.0.1:8000/patient
```

depending on local display role.

---

# 29. Error Handling

System must explicitly handle:

- camera unavailable,
- camera disconnect/failure,
- invalid calibration,
- wrong calibration resolution,
- missing headgear geometry,
- insufficient marker assignments,
- marker loss,
- ambiguous blobs,
- high reprojection error,
- impossible pose jump,
- browser disconnect,
- disk logging failure,
- low storage,
- malformed API requests.

The tracking engine must fail safe to `LOST` rather than continue presenting untrustworthy stale position data.

---

# 30. Testing Strategy

## 30.1 Unit Tests

### Projection
Known 3-D points + synthetic camera pose → expected 2-D points.

### Pose Recovery
Synthetic 2-D projections → recovered pose within numerical tolerance.

### Noise
Add Gaussian pixel noise and characterize pose error.

### Missing Markers
Verify correct behavior with all combinations of four visible markers.

### Outlier
Inject one incorrect blob among five observations.

### Association
Move synthetic pose slowly and ensure identities remain stable.

### Motion Metric
Verify known translation and rotation produce expected effective displacement.

### Coordinate Signs
Explicitly test patient-right/left and screen-up/down behavior.

### State Machine
Verify legal transitions and lost/degraded behavior.

## 30.2 Recorded Frame Fixtures

Although v1 does not record session video, development may use a small git-excluded or intentionally curated test-image set.

Store representative still frames for:

- strong reflections,
- low exposure,
- saturation,
- partial occlusion,
- background bright objects,
- merged markers,
- different camera angles.

## 30.3 Synthetic Simulation

Create a simulator that:

1. loads camera calibration,
2. loads headgear points,
3. generates synthetic rigid poses,
4. projects markers,
5. adds configurable pixel noise/dropout/outliers,
6. runs association and pose estimator,
7. reports recovery errors.

This allows vision geometry development before the physical apparatus is complete.

---

# 31. Bench Validation Plan

The 0.5-mm target must be validated experimentally rather than inferred from pixel resolution alone.

## 31.1 Static Jitter

With rigid headgear and camera:

- record several minutes,
- calculate pose jitter,
- calculate combined-metric jitter,
- examine thermal drift,
- examine marker centroid drift.

## 31.2 Known Translation

Move fiducial rig using a known translation fixture:

- 0.25 mm
- 0.5 mm
- 1 mm
- 2 mm
- 5 mm

Test along each primary axis where possible.

For each:

- repeated trials,
- forward/reverse motion,
- bias,
- standard deviation,
- hysteresis,
- cross-axis coupling.

## 31.3 Known Rotation

Apply small known rotations such as:

- 0.1°
- 0.25°
- 0.5°
- 1°
- 2°

Compare:

- estimated angle,
- resulting effective displacement metric.

## 31.4 Camera Distance

Repeat validation at practical near/mid/far camera distances.

Determine a recommended working-distance envelope.

## 31.5 Camera Orientation

Repeat with the cart/camera repositioned between sessions to verify that metric tracking does not depend on a particular camera orientation.

## 31.6 Occlusion

Test:

- five visible,
- each possible single-marker loss,
- transient marker loss/reacquisition,
- three visible,
- blob collision.

## 31.7 Lighting

Test:

- controlled darkness,
- typical room lighting,
- bright background objects,
- external IR contamination if relevant.

## 31.8 Preliminary Engineering Targets

These are provisional targets to guide development, not clinical acceptance criteria:

- sustained tracking output ≥ 20 Hz,
- normal tracking with any suitable four of five markers,
- no silent continuation after tracking loss,
- sub-millimeter static stability,
- repeatable detection of a 0.5-mm imposed displacement,
- patient pose updates subjectively immediate over local HDMI,
- low-latency WebSocket behavior over a normal local Wi-Fi network.

Define tighter numerical pass/fail thresholds after first bench characterization.

---

# 32. Development Phases

## Phase 0 — Hardware Bring-Up

Deliver:

- git repository,
- Pi installation script,
- camera diagnostic utility,
- live 1080p/target-mode capture,
- manual exposure/gain control,
- FPS benchmark.

Exit criterion:

Camera runs reliably at the selected mode.

## Phase 1 — Blob Detection

Deliver:

- grayscale processing,
- threshold controls,
- candidate filtering,
- centroid overlay,
- provider diagnostic page.

Exit criterion:

Five physical fiducials can be detected reliably in representative setup conditions.

## Phase 2 — Calibration and Metric Pose

Deliver:

- calibration utility,
- headgear model,
- manual marker assignment,
- PnP pose,
- reprojection overlays,
- 6-DOF output.

Exit criterion:

Known motion of the headgear produces plausible metric pose changes.

## Phase 3 — Robust Tracking

Deliver:

- predictive association,
- occlusion/reacquisition,
- state machine,
- baseline,
- filtering,
- combined motion metric.

Exit criterion:

Stable tracking survives normal small movement and single-marker occlusion.

## Phase 4 — Interfaces

Deliver:

- provider page,
- patient page,
- WebSocket protocol,
- MJPEG provider stream,
- 2-D patient feedback.

Exit criterion:

Provider and patient browsers can operate simultaneously without reducing tracking rate.

## Phase 5 — Logging and Validation

Deliver:

- session logs,
- metadata,
- benchmark tools,
- synthetic tests,
- motion fixture characterization.

Exit criterion:

Quantified evidence establishes whether the 0.5-mm design goal is achievable with current optics/mechanics.

## Phase 6 — Deployment Hardening

Deliver:

- systemd service,
- browser kiosk launch,
- recovery behavior,
- startup diagnostics,
- storage monitoring,
- clean shutdown.

---

# 33. Future Development Beyond V1

The following should be anticipated architecturally but not allowed to delay the v1 core.

## 33.1 Automatic Constellation Initialization

Replace provider marker assignment with automatic geometric identification.

Potential approach:

1. detect candidate blobs,
2. enumerate candidate marker correspondences,
3. solve candidate poses,
4. compare pairwise/projected geometry,
5. choose lowest reprojection-error physically plausible solution.

Known asymmetric 3-D marker geometry should make this practical.

Retain manual assignment as fallback.

## 33.2 Improved Fiducial Identification

If geometric identity is insufficient:

- different marker diameters,
- asymmetric reflectivity,
- hybrid printed marker + sphere,
- AprilTags in unobtrusive locations,
- active coded IR LEDs.

Do not adopt AprilTags unless they provide a demonstrated advantage over spherical fiducials in the actual positioning envelope.

## 33.3 IMU Fusion

Add an IMU to the headgear.

Use vision as the drift-free absolute reference and IMU as a high-rate short-term measurement.

Potential architecture:

```text
IMU 100–400 Hz ─┐
                 ├── EKF / error-state filter ──► fused pose
Vision 20–30 Hz ─┘
```

Benefits:

- lower apparent latency,
- improved angular dynamics,
- bridging brief visual occlusion.

Vision should correct inertial drift, particularly lateral/longitudinal translation.

## 33.4 Camera-Motion Detection

A separate IMU rigidly mounted to the camera/cart could identify camera movement during a session.

This is different from a head-mounted IMU.

Possible behavior:

- detect cart impact,
- immediately invalidate baseline,
- require re-zero or camera recovery.

## 33.5 Multi-Camera Tracking

Add a second camera if occlusion or depth accuracy limits v1.

Benefits:

- redundant marker visibility,
- direct stereo triangulation,
- improved depth,
- better robustness against overlapping blobs.

Keep the current tracker API abstract enough that observations can eventually contain a `camera_id`.

## 33.6 Camera Upgrade

If OV5647 limits performance, evaluate:

- higher-resolution Raspberry Pi cameras,
- global-shutter camera,
- narrow-band IR filtering,
- controlled external IR illumination,
- optics selected specifically for working distance/FOV.

A camera upgrade should not require changes to the web/API/session architecture.

## 33.7 Patient Display Registration Wizard

Future system should remove the fixed-screen-orientation assumption.

Potential workflow:

- define screen orientation relative to patient/headgear,
- calibrate sign and gain,
- support screen placed at different patient angles,
- store display profile.

## 33.8 Anatomical / Radiological Registration

Replace generic head-envelope displacement with displacement of a defined anatomical or imaging target.

Potential inputs:

- known headgear-to-anatomy transform,
- target point coordinates,
- planned imaging target,
- external registration procedure.

Then calculate physical target displacement directly from measured pose.

## 33.9 Motion Thresholds and Alarms

After measurement validation:

- configurable warning threshold,
- configurable stop/critical threshold,
- dwell time,
- hysteresis,
- audible/visual provider alerts,
- patient feedback changes.

Threshold logic must consider tracking confidence.

## 33.10 Session Review

Add plots of:

- effective motion vs time,
- translations,
- rotations,
- marker count,
- reprojection error,
- lost/degraded events.

No video is necessary for this feature.

## 33.11 Video Recording

Optional future diagnostic mode only.

If implemented:

- encode asynchronously,
- hardware-accelerate where possible,
- never block pose estimation,
- store timestamps aligned to tracking samples,
- make recording opt-in.

## 33.12 Low-Latency Provider Video

If MJPEG latency is unacceptable:

- evaluate WebRTC or another low-latency transport.

Do not change the pose WebSocket path.

## 33.13 Raspberry Pi Access Point

Allow the Pi to create a dedicated local Wi-Fi network.

Potential UX:

```text
SSID: HeadTracker-XXXX
URL:  http://headtrack.local
```

This would allow a patient tablet/laptop to connect without institutional Wi-Fi.

## 33.14 Hardware Trigger / Scanner Synchronization

Potential future I/O:

- TTL input/output,
- GPIO event marker,
- synchronization pulses,
- scanner/exam event annotations.

Log hardware events against the same monotonic clock as tracking data.

## 33.15 Remote API

Expose a documented machine-readable interface for external research software.

Potential:

- WebSocket pose stream,
- REST session controls,
- event markers,
- health/status endpoint.

## 33.16 Calibration Fixture

Develop a dedicated calibration/validation fixture for routine QA.

Could validate:

- camera intrinsics,
- scale,
- fiducial geometry,
- 0.5-mm step response,
- repeatability.

## 33.17 Clinical / Modality-Specific Engineering

Before use in or immediately adjacent to actual clinical imaging equipment, separately evaluate requirements such as:

- MRI compatibility and projectile/RF hazards,
- radiation tolerance,
- electromagnetic compatibility,
- optical/IR exposure safety,
- electrical safety,
- infection control,
- mechanical safety,
- regulatory classification,
- clinical software validation.

V1 must not imply compliance with these requirements.

---

# 34. Developer Implementation Guidance

## 34.1 Keep Core Tracking Independent

The core tracker should accept an image/frame and return a typed result.

Conceptually:

```python
TrackingResult = tracker.process(frame, metadata)
```

Do not put FastAPI objects, HTML state, or socket code inside the tracker.

## 34.2 Use Typed Models

Define typed structures for:

- BlobCandidate
- MarkerObservation
- MarkerTrack
- CameraCalibration
- HeadgearModel
- Pose
- TrackingQuality
- TrackingResult
- SessionMetadata
- TrackingConfig

## 34.3 Preserve Raw Measurements

Do not overwrite raw values with filtered values.

Keep:

```text
raw detection
raw pose
filtered pose
derived metric
display value
```

separate.

## 34.4 Prefer Deterministic Algorithms

For v1:

- fixed thresholds,
- geometric association,
- calibrated pose estimation,
- explicit filters.

Avoid ML unless deterministic approaches demonstrably fail.

## 34.5 Reproducibility

Every session should contain enough metadata to determine:

- software revision,
- calibration,
- geometry,
- configuration.

## 34.6 Debuggability

Provider debug mode should allow visualizing:

- candidate blobs,
- accepted markers,
- rejected blobs,
- predicted marker positions,
- residual vectors,
- raw pose,
- filtered pose,
- timing information.

This will be essential during bench validation.

---

# 35. Initial Acceptance Definition

V1 should be considered feature-complete when:

1. Pi boots and starts the tracking service reliably.
2. Camera captures at ≥20 processed frames/s.
3. Provider can tune exposure/gain/blob parameters.
4. Provider can identify at least four visible fiducials.
5. System estimates a calibrated 6-DOF pose.
6. `Start Tracking` establishes a baseline.
7. Pose is reported relative to the baseline.
8. Single-marker occlusion does not normally terminate tracking.
9. Lost markers can be reacquired.
10. Tracking transitions explicitly to degraded/lost when quality is insufficient.
11. Provider sees live overlays and diagnostic metrics.
12. Patient sees a responsive 2-D movement dot.
13. Provider and patient UIs can operate simultaneously.
14. Local HDMI and LAN browser use both function.
15. Session tracking data and metadata are saved.
16. Synthetic pose tests pass.
17. Bench tests quantify static jitter and known 0.5-mm motion performance.
18. No video recording is required for normal operation.

Meeting these criteria does **not** establish clinical accuracy. It establishes a functioning research prototype ready for quantitative validation and iteration.

---

# 36. Reference Technology Notes

At the time of this specification:

- Raspberry Pi's supported modern Python camera interface is **Picamera2**, built on libcamera.
- The legacy original PiCamera stack is deprecated/unsupported for modern development.
- Arducam documents the OV5647 as a 5 MP rolling-shutter sensor supporting 1080p30, with Raspberry Pi 5 support in current Raspberry Pi OS camera stacks.
- FastAPI supports WebSocket endpoints suitable for the low-bandwidth pose/state stream.

The developer should verify exact camera modes and control capabilities against the physical Arducam module during Phase 0 rather than relying exclusively on nominal documentation.

---

# 37. Recommended First Git Milestone

The first commit series should produce the smallest vertical slice:

```text
OV5647
  ↓
Picamera2 frame
  ↓
threshold/blob detector
  ↓
provider overlay
  ↓
manual marker IDs
  ↓
known 3-D headband model
  ↓
solvePnP
  ↓
relative pose
  ↓
WebSocket
  ↓
patient dot
  ↓
CSV
```

Do not begin with automatic marker recognition, IMU fusion, video recording, or complex frontend tooling.

The core research question is whether the camera + fiducial geometry can provide sufficiently stable and accurate relative head-pose estimates around the **0.5-mm** scale. The software architecture should make answering that question as quickly and cleanly as possible.
