# Toupcam.py Knowledge Graph

## Scope
This graph is focused on the first UI stage:
- connect to a camera
- show live image
- control a few basic parameters with buttons

## Main Entities In `toupcam.py`
- `Toupcam` class: main API wrapper over native SDK (`ctypes`)
- `ToupcamDeviceV2`: discovered camera descriptor (`displayname`, `id`, `model`)
- `ToupcamModelV2`: model capabilities and flags
- `ToupcamFrameInfoV2/V3/V4`: frame metadata containers
- `HRESULTException`: SDK error wrapper
- constants:
- `TOUPCAM_OPTION_*` for runtime options
- `TOUPCAM_EVENT_*` for callback events
- `TOUPCAM_FLAG_*` for model capabilities
- HRESULT constants (`E_PENDING`, `E_BUSY`, `E_ACCESSDENIED`, ...)

## Minimal API For UI (MVP)
1. Discover cameras:
- `Toupcam.EnumV2()`
2. Open selected camera:
- `Toupcam.Open(cam_id)`
3. Read frame size:
- `cam.get_Size()`
4. Configure preview mode:
- `cam.put_Option(TOUPCAM_OPTION_TRIGGER, 0)` (video mode)
- `cam.put_Option(TOUPCAM_OPTION_RGB, 0)` (RGB24 output)
- `cam.put_AutoExpoEnable(0|1|2)`
5. Start capture loop:
- `cam.StartPullModeWithCallback(...)`
- `cam.PullImageV2(buffer, 24, None)` in timer/polling loop
6. Stop and release:
- `cam.Stop()` (optional but preferred)
- `cam.Close()`

## Optional UI Buttons (First Iteration)
- on/off:
- ON -> `Toupcam.EnumV2()` -> `Toupcam.Open(id)` -> `cam.get_Size()` -> `cam.StartPullModeWithCallback(...)`
- OFF -> `cam.Stop()` -> `cam.Close()`
- exposure:
- auto/manual mode -> `cam.put_AutoExpoEnable(1|0)`
- manual value -> `cam.put_ExpoTime(us)`, `cam.get_ExpoTime()`, `cam.get_ExpTimeRange()`
- gain:
- `cam.put_ExpoAGain(v)`, `cam.get_ExpoAGain()`, `cam.get_ExpoAGainRange()`
- image orientation:
- `cam.put_HFlip(bool)`, `cam.put_VFlip(bool)`
- single frame:
- live-mode variant: take current frame from the latest `cam.PullImageV2(...)` result
- trigger variant: `cam.put_Option(TOUPCAM_OPTION_TRIGGER, 1)` -> `cam.Trigger(1)` -> `cam.PullImageV2(...)`
- still-snap variant: `cam.Snap(index)` + `cam.PullStillImageV2(...)`
- ROI:
- `cam.put_Roi(x, y, w, h)`, `cam.get_Roi()`

## Knowledge Graph (Architecture)
```mermaid
flowchart TD
    UI[Camera UI Window]
    SDK[toupcam.py]
    Native[Native DLL/SO/DYLIB]

    UI -->|uses| SDK
    SDK -->|ctypes bridge| Native

    SDK --> C1[Toupcam class]
    SDK --> C2[ToupcamDeviceV2]
    SDK --> C3[ToupcamModelV2]
    SDK --> C4[ToupcamFrameInfoV2/V3/V4]
    SDK --> C5[HRESULTException]
    SDK --> C6[TOUPCAM_OPTION_*]
    SDK --> C7[TOUPCAM_EVENT_*]
    SDK --> C8[TOUPCAM_FLAG_*]
```

## Knowledge Graph (Live Preview Call Flow)
```mermaid
flowchart LR
    A[EnumV2] --> B[Open(camId)]
    B --> C[get_Size]
    C --> D[allocate frame buffer]
    D --> E[put_Option TRIGGER=0]
    E --> F[put_Option RGB=0]
    F --> G[put_AutoExpoEnable]
    G --> H[StartPullModeWithCallback]
    H --> I[PullImageV2 in timer loop]
    I --> J[Convert buffer to UI image]
    J --> K[Render in widget]
    K --> I
    B --> L[Close]
```

## Knowledge Graph (Button Action Flow)
```mermaid
flowchart TD
    BTN1[Button ON] --> E1[EnumV2]
    E1 --> E2[Open]
    E2 --> E3[get_Size]
    E3 --> E4[StartPullModeWithCallback]
    E4 --> E5[PullImageV2 loop]

    BTN2[Button OFF] --> O1[Stop]
    O1 --> O2[Close]

    BTN3[Button Exposure +/-] --> X1[get_ExpTimeRange]
    X1 --> X2[get_ExpoTime]
    X2 --> X3[put_ExpoTime]

    BTN4[Button Single Frame] --> S1{Mode}
    S1 -->|live mode| S2[Use latest PullImageV2 frame]
    S1 -->|trigger mode| S3[put_Option TRIGGER=1]
    S3 --> S4[Trigger 1]
    S4 --> S5[PullImageV2 one frame]
```

## Event/Error Mapping For UI Logic
- Event path (if callback handler is used):
- `TOUPCAM_EVENT_IMAGE` -> call `PullImageV2(...)`
- `TOUPCAM_EVENT_DISCONNECTED` -> show reconnect state and close handle
- `TOUPCAM_EVENT_ERROR` -> show error banner/log and stop stream
- Error handling:
- `HRESULTException` with `E_PENDING` during polling means "no frame yet"; do not treat as fatal
- `E_BUSY` means device is already in use
- `E_ACCESSDENIED` often means permission issue (notably Linux/udev)

## Function Groups Inside `Toupcam`
- lifecycle:
- `EnumV2`, `Open`, `OpenByIndex`, `Close`, `Stop`, `Pause`
- frame acquisition:
- `StartPullModeWithCallback`, `PullImageV2`, `PullStillImageV2`, `WaitImageV3/V4`, `PullImageV3/V4`
- camera geometry:
- `get_Size`, `put_Size`, `get_Resolution`, `put_Roi`, `get_Roi`
- exposure/gain:
- `put_AutoExpoEnable`, `get_ExpoTime`, `put_ExpoTime`, `get_ExpoAGain`, `put_ExpoAGain`
- image controls:
- `put_HFlip`, `put_VFlip`, `put_Brightness`, `put_Contrast`, `put_Gamma`, `put_Hue`, `put_Saturation`
- generic options:
- `put_Option`, `get_Option`
- still/trigger:
- `Snap`, `SnapN`, `Trigger`, `TriggerSync`

## Direct Links To Key Definitions
- `toupcam.py:827` `class Toupcam`
- `toupcam.py:1065` `EnumV2`
- `toupcam.py:1109` `Open`
- `toupcam.py:1147` `Close`
- `toupcam.py:1161` `StartPullModeWithCallback`
- `toupcam.py:1282` `PullImageV2`
- `toupcam.py:1290` `PullStillImageV2`
- `toupcam.py:1374` `Stop`
- `toupcam.py:1393` `Trigger`
- `toupcam.py:1433` `get_Size`
- `toupcam.py:1538` `put_AutoExpoEnable`
- `toupcam.py:1597` `put_ExpoTime`
- `toupcam.py:1613` `put_ExpoAGain`
- `toupcam.py:1718` `put_VFlip`
- `toupcam.py:1728` `put_HFlip`
- `toupcam.py:1897` `put_Option`
- `toupcam.py:1985` `put_Roi`

## Practical "Needed Now" Set
- required now:
- `EnumV2`, `Open`, `get_Size`, `StartPullModeWithCallback`, `PullImageV2`, `Close`
- required now + basic controls:
- `put_Option`, `put_AutoExpoEnable`, `get_ExpTimeRange`, `get_ExpoTime`, `put_ExpoTime`, `put_ExpoAGain`, `Stop`, `Trigger`
- postpone for later:
- advanced WB/histogram/flash/UART/pipe/update/AF helpers
