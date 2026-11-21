# Wrist Paddle

Move your right hand left and right to steer a paddle on the Pi display. Keep the ball in play for as many returns as you can. The first version needs one player, one camera, and one screen.

**Play on your Mac:** from this repository, run:

```bash
uv run --extra game wrist-paddle
```

Move the mouse horizontally, press **Space** to serve, and **Esc** to quit. Each paddle return earns one point; a miss ends the round. Press Space again to replay. The best score lasts for the session. The game dependencies are optional for [NoteTaker](../README.md).

**Status:** mouse mode and game logic tested locally. The Pi wrist adapter is implemented; physical camera tracking and Hailo-10H performance are not yet verified.

## Update the code on the Pi

Use a terminal inside the Pi desktop session, either on its monitor or through remote desktop. A plain SSH session does not open the game on your Mac.

For an existing checkout (replace the path with its actual location):

```bash
cd /path/to/NoteTaker
git status --short
git switch main
git pull --ff-only origin main
uv sync --locked --extra game
uv run --extra game wrist-paddle
```

If `git status` shows local edits, preserve them before updating; do not discard them to force a pull. If the checkout does not exist yet, run `git clone https://github.com/Kevinsgans/NoteTaker.git`, then enter that directory and run the two `uv` commands above. These instructions assume Git and uv are installed.

First verify mouse mode opens and plays. Close it with Esc before testing the camera. NoteTaker's scanner and the pose demo must also be stopped before the game uses the camera.

## First experiment: can the camera follow your wrist?

Use the Raspberry Pi 5, Camera Module 3, and AI HAT+ 2. With the full Hailo application stack installed, run the following **on the Pi, from the hailo-apps checkout**. These commands run the upstream pose demo, not the game:

```bash
source setup_env.sh
hailo-pose --arch hailo10h --list-models
```

If a compatible pose model is available and installed, start the camera demo:

```bash
hailo-pose --arch hailo10h --input rpi --show-fps
```

Stand facing the camera and move one wrist across the frame. Confirm the demo follows it and record the model name and displayed FPS. The [pose README](https://github.com/hailo-ai/hailo-apps/blob/main/hailo_apps/python/pipeline_apps/pose_estimation/README.md) illustrates older Hailo devices, so verify the model for the **10H** before building around it. If no compatible model is listed, continue with mouse input on the Mac while resolving device support. See the [Hailo run guide](https://github.com/hailo-ai/hailo-apps/blob/main/doc/user_guide/running_applications.md) for setup and CLI options.

## Play using your wrist on the Pi

After the upstream demo works, stop it with Ctrl+C to free the camera. In the terminal with the Hailo environment still active, save its interpreter path, then change to **this project's checkout** and launch the game:

```bash
POSE_PYTHON="$(command -v python)"
cd /path/to/NoteTaker
uv run --extra game wrist-paddle --input pose --pose-python "$POSE_PYTHON"
```

Replace the checkout path with your local directory. Use the Pi desktop/display. The game runs its pose worker in the Hailo environment and keeps Pygame in the project's environment. If the upstream demo required a specific Hailo-10H pose model, pass the same `--hef-path /path/to/model.hef` here.

Face the camera as the only player and press Space. Move your right wrist left or right. The Python [pose callback](https://github.com/hailo-ai/hailo-apps/blob/main/hailo_apps/python/pipeline_apps/pose_estimation/pose_estimation.py) supplies person-relative wrist coordinates; the adapter converts them to frame coordinates, and the game mirrors and smooths them. If the wrist disappears for half a second, play pauses. Show your wrist again to resume. In pose mode the FPS readout counts pose callbacks received per second; in mouse mode it shows display FPS.

To record the tracking status and score during a playtest (from the same terminal):

```bash
set -o pipefail
uv run --extra game wrist-paddle --input pose --pose-python "$POSE_PYTHON" 2>&1 | tee wrist-paddle-full.log | rg --line-buffered '\[wrist_paddle\]' > wrist-paddle-debug.log
```

The full log preserves Hailo initialization errors and tracebacks, which may not have the game prefix. If the pose process stops, inspect `wrist-paddle-full.log` as well as the focused debug log.

Run the game logic and adapter tests with `uv run pytest -q tests/test_paddle.py`.

**First playtest:** finish a round using only your wrist after pressing Start. Check that moving left and right reaches both edges, one return gives exactly one point, and briefly stepping out of view pauses play without costing a round. Record one minute of play with the observed pose FPS and any missed or jittery movements. That is enough for the first demo.

