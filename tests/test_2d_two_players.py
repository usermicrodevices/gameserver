#!/usr/bin/env python3
"""Minimal 2D network-sync test client for the gameserver.

It speaks the same wire protocol as pyf3d's websocket client:
  protocol_negotiation -> authentication -> player_position messages.
It shows a white 2D plane with a colored dot and trail for this client and
for every remote player received from the server.  Intended to be run twice
(one process per player) to verify that player positions are synchronized.

Run from the repository root with one of the pyf3d copies' venv, e.g.:

  DISPLAY=:0 build/client_a/venv/bin/python3 tests/test_2d_two_players.py \
      --login p2d_alpha_1355 --password p2dpass --color red \
      --base-x -8 --base-z 0 --pos-x 60 --pos-y 120 \
      --out tests/screenshots/2d_alpha.ppm
"""

import argparse
import json
import math
import random
import threading
import time

import glfw
from OpenGL.GL import *
from websockets.sync.client import connect

WINDOW_W, WINDOW_H = 720, 540
VIEW_HALF_X = 20.0
VIEW_HALF_Z = 15.0

COLORS = {
    "red": (0.90, 0.10, 0.10),
    "blue": (0.10, 0.20, 0.90),
    "green": (0.10, 0.65, 0.15),
    "orange": (0.95, 0.55, 0.05),
    "purple": (0.55, 0.15, 0.75),
}


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--server", default="ws://127.0.0.1:8080/game")
    p.add_argument("--login", required=True)
    p.add_argument("--password", required=True)
    p.add_argument("--color", default="red", choices=sorted(COLORS))
    p.add_argument("--base-x", type=float, default=0.0)
    p.add_argument("--base-z", type=float, default=0.0)
    p.add_argument("--range", type=float, default=5.5,
                   help="max distance from base along x/z")
    p.add_argument("--speed", type=float, default=4.0)
    p.add_argument("--send-interval", type=float, default=0.5,
                   help="seconds between player_position messages "
                        "(pyf3d uses 0.5 s)")
    p.add_argument("--duration", type=float, default=5.0)
    p.add_argument("--hold", type=float, default=3.0,
                   help="keep the window visible after the motion ends")
    p.add_argument("--pos-x", type=int, default=60)
    p.add_argument("--pos-y", type=int, default=120)
    p.add_argument("--out", default="")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--no-window", action="store_true",
                   help="collect data without opening a window")
    return p.parse_args()


def remote_color_for(name):
    low = (name or "").lower()
    if "alpha" in low:
        return COLORS["red"]
    if "beta" in low:
        return COLORS["blue"]
    return COLORS["green"]


def draw_dot(x, z, color, radius=0.42):
    glColor3f(*color)
    glBegin(GL_TRIANGLE_FAN)
    glVertex2f(x, z)
    for i in range(21):
        a = 2.0 * math.pi * i / 20.0
        glVertex2f(x + math.cos(a) * radius, z + math.sin(a) * radius)
    glEnd()


def render(window, state, lock):
    width, height = glfw.get_framebuffer_size(window)
    glViewport(0, 0, width, height)
    glClearColor(1.0, 1.0, 1.0, 1.0)
    glClear(GL_COLOR_BUFFER_BIT)

    glMatrixMode(GL_PROJECTION)
    glLoadIdentity()
    glOrtho(-VIEW_HALF_X, VIEW_HALF_X, -VIEW_HALF_Z, VIEW_HALF_Z, -1.0, 1.0)
    glMatrixMode(GL_MODELVIEW)
    glLoadIdentity()

    # Light grid so the white plane reads as a 2D map.
    glLineWidth(1.0)
    glColor3f(0.88, 0.88, 0.88)
    glBegin(GL_LINES)
    for gx in range(-20, 21, 5):
        glVertex2f(float(gx), -VIEW_HALF_Z)
        glVertex2f(float(gx), VIEW_HALF_Z)
    for gz in range(-15, 16, 5):
        glVertex2f(-VIEW_HALF_X, float(gz))
        glVertex2f(VIEW_HALF_X, float(gz))
    glEnd()

    with lock:
        self_color = state["self_color"]
        self_trail = list(state["self_trail"])
        self_pos = state["self_pos"]
        remotes = {
            pid: {
                "name": r.get("name", "?"),
                "color": r.get("color", COLORS["green"]),
                "trail": list(r.get("trail", [])),
                "pos": r.get("pos"),
            }
            for pid, r in state["remotes"].items()
        }

    for r in remotes.values():
        if len(r["trail"]) >= 2:
            glLineWidth(2.0)
            glColor3f(*r["color"])
            glBegin(GL_LINE_STRIP)
            for px, pz in r["trail"]:
                glVertex2f(px, pz)
            glEnd()

    if len(self_trail) >= 2:
        glLineWidth(2.5)
        glColor3f(*self_color)
        glBegin(GL_LINE_STRIP)
        for px, pz in self_trail:
            glVertex2f(px, pz)
        glEnd()

    if self_pos is not None:
        draw_dot(self_pos[0], self_pos[1], self_color)
    for r in remotes.values():
        if r["pos"] is not None:
            draw_dot(r["pos"][0], r["pos"][1], r["color"])


def save_screenshot(window, out_path):
    width, height = glfw.get_framebuffer_size(window)
    glReadBuffer(GL_BACK)
    glFinish()
    glPixelStorei(GL_PACK_ALIGNMENT, 1)
    raw = glReadPixels(0, 0, width, height, GL_RGB, GL_UNSIGNED_BYTE)
    if isinstance(raw, memoryview):
        raw = raw.tobytes()
    stride = width * 3
    rows = [raw[i * stride:(i + 1) * stride] for i in range(height)]
    rows.reverse()
    with open(out_path, "wb") as f:
        f.write(b"P6\n%d %d\n255\n" % (width, height))
        for row in rows:
            f.write(row)
    return width, height


def network_loop(args, state, lock, rng):
    my_id = None
    start = time.time()
    motion_start = None
    hold_until = None
    next_send = 0.0
    send_dt = max(0.05, args.send_interval)
    pos = [args.base_x, 20.0, args.base_z]
    heading = rng.uniform(0.0, 2.0 * math.pi)
    last_tick = None

    def on_message(raw):
        nonlocal my_id
        try:
            data = json.loads(raw)
        except Exception:
            return
        msg = data.get("msg")
        if msg == "authentication":
            pid = int(data.get("player_id", 0) or 0)
            if pid:
                my_id = pid
                state["my_id"] = pid
                state["status"] = "authenticated"
                print(f"[{args.login}] authenticated as player {pid} "
                      f"({data.get('desc', '')})", flush=True)
        elif msg == "player_spawn":
            pid = int(data.get("player_id", 0) or 0)
            if pid and pid != my_id:
                name = data.get("name", "?")
                spawn_pos = data.get("position") or [0.0, 0.0, 0.0]
                with lock:
                    r = state["remotes"].setdefault(pid, {
                        "name": name,
                        "color": remote_color_for(name),
                        "trail": [],
                        "pos": (float(spawn_pos[0]), float(spawn_pos[2])),
                    })
                    r["name"] = name
                    r["color"] = remote_color_for(name)
                print(f"[{args.login}] remote spawn: {name} (id {pid})", flush=True)
        elif msg == "player_despawn":
            pid = int(data.get("player_id", 0) or 0)
            with lock:
                state["remotes"].pop(pid, None)
        elif msg == "player_position":
            pid = int(data.get("player_id", 0) or 0)
            if pid and pid != my_id:
                x = float(data.get("x", 0.0))
                z = float(data.get("z", 0.0))
                name = data.get("name", "")
                with lock:
                    r = state["remotes"].setdefault(pid, {
                        "name": name or "?",
                        "color": remote_color_for(name),
                        "trail": [],
                        "pos": (x, z),
                    })
                    if name:
                        r["name"] = name
                        r["color"] = remote_color_for(name)
                    r["trail"].append((x, z))
                    if len(r["trail"]) > 4000:
                        del r["trail"][: len(r["trail"]) - 4000]
                    r["pos"] = (x, z)

    try:
        with connect(args.server, max_size=4 * 1024 * 1024) as ws:
            state["status"] = "connected"
            print(f"[{args.login}] connected to {args.server}", flush=True)
            ws.send(json.dumps({
                "msg": "protocol_negotiation",
                "protocol": "websocket",
                "version": 1,
            }))
            ws.send(json.dumps({
                "msg": "authentication",
                "login": args.login,
                "password": args.password,
                "x": args.base_x,
                "y": 20.0,
                "z": args.base_z,
            }))

            while my_id is None and time.time() - start < 8.0:
                try:
                    raw = ws.recv(timeout=0.1)
                except TimeoutError:
                    continue
                on_message(raw)
                # The authentication reply is preceded by other messages
                # (player_spawn, chunk_params); keep draining.

            if my_id is None:
                print(f"[{args.login}] authentication timed out", flush=True)
                return

            while True:
                # Process incoming messages (non-blocking with a short timeout).
                try:
                    raw = ws.recv(timeout=0.005)
                except TimeoutError:
                    pass
                else:
                    on_message(raw)

                now = time.time()
                if motion_start is None:
                    motion_start = now
                    last_tick = now
                    next_send = now
                elapsed = now - motion_start

                if elapsed <= args.duration:
                    if now >= next_send:
                        dt = min(0.1, max(0.001, now - last_tick))
                        last_tick = now
                        heading += rng.gauss(0.0, 1.5) * dt
                        pos[0] += math.cos(heading) * args.speed * dt
                        pos[2] += math.sin(heading) * args.speed * dt
                        lo_x, hi_x = args.base_x - args.range, args.base_x + args.range
                        lo_z, hi_z = args.base_z - args.range, args.base_z + args.range
                        if pos[0] < lo_x:
                            pos[0] = lo_x
                            heading = math.pi - heading
                        elif pos[0] > hi_x:
                            pos[0] = hi_x
                            heading = math.pi - heading
                        if pos[2] < lo_z:
                            pos[2] = lo_z
                            heading = -heading
                        elif pos[2] > hi_z:
                            pos[2] = hi_z
                            heading = -heading
                        with lock:
                            state["self_pos"] = (pos[0], pos[2])
                            state["self_trail"].append((pos[0], pos[2]))
                        ws.send(json.dumps({
                            "msg": "player_position",
                            "timestamp": int(now * 1000),
                            "player_id": my_id,
                            "x": round(pos[0], 3),
                            "y": round(pos[1], 3),
                            "z": round(pos[2], 3),
                        }))
                        next_send += send_dt
                        if next_send < now:
                            next_send = now + send_dt
                else:
                    if hold_until is None:
                        hold_until = now + args.hold
                        with lock:
                            # Capture while both clients are still connected
                            # (before the longer-lived client receives the
                            # other's despawn).
                            state["capture_at"] = now + min(0.75, max(0.0, args.hold))
                            rcount = len(state["remotes"])
                            rlens = {pid: len(r["trail"])
                                     for pid, r in state["remotes"].items()}
                        print(f"[{args.login}] motion done: self points="
                              f"{len(state['self_trail'])}, remote players={rcount} "
                              f"trails={rlens}", flush=True)
                    if now >= hold_until:
                        break
                time.sleep(0.001)
    except Exception as err:
        print(f"[{args.login}] network error: {err!r}", flush=True)
    finally:
        with lock:
            state["finished"] = True


def main():
    args = parse_args()
    rng = random.Random(args.seed if args.seed is not None else args.login)
    lock = threading.Lock()
    state = {
        "self_color": COLORS[args.color],
        "self_trail": [],
        "self_pos": (args.base_x, args.base_z),
        "remotes": {},
        "my_id": None,
        "status": "starting",
        "finished": False,
    }

    if args.no_window:
        t = threading.Thread(target=network_loop,
                             args=(args, state, lock, rng), daemon=False)
        t.start()
        t.join()
        return

    if not glfw.init():
        raise SystemExit("Failed to initialize GLFW")
    glfw.window_hint(glfw.RESIZABLE, False)
    window = glfw.create_window(WINDOW_W, WINDOW_H,
                                f"2D sync test - {args.login}", None, None)
    if not window:
        glfw.terminate()
        raise SystemExit("Failed to create window")
    glfw.make_context_current(window)
    if glfw.get_platform() != glfw.PLATFORM_WAYLAND:
        glfw.set_window_pos(window, args.pos_x, args.pos_y)
    # Ignore window-manager close requests so a stray alt-F4 cannot cut the
    # 5-second test short.
    glfw.set_window_close_callback(
        window, lambda w: print(f"[{args.login}] ignoring close request", flush=True))
    glfw.swap_interval(1)

    net_thread = threading.Thread(target=network_loop,
                                  args=(args, state, lock, rng), daemon=True)
    net_thread.start()

    try:
        captured = False
        while not glfw.window_should_close(window) and not state["finished"]:
            glfw.make_context_current(window)
            render(window, state, lock)
            if args.out and not captured:
                capture_at = state.get("capture_at")
                if capture_at is not None and time.time() >= capture_at:
                    glFinish()
                    save_screenshot(window, args.out)
                    captured = True
                    print(f"[{args.login}] screenshot saved: {args.out}", flush=True)
            glfw.swap_buffers(window)
            glfw.poll_events()
            time.sleep(0.005)
        # Render one final frame so the saved screenshot has the complete
        # trails, even if the last network update happened just before exit.
        glfw.make_context_current(window)
        render(window, state, lock)
        glFinish()
        if args.out and not captured:
            # Read the freshly rendered back buffer before swapping; after a
            # swap GL_BACK is the previous/undefined frame on some drivers.
            save_screenshot(window, args.out)
            print(f"[{args.login}] screenshot saved: {args.out}", flush=True)
        glfw.swap_buffers(window)
        glfw.poll_events()
    finally:
        net_thread.join(timeout=2.0)
        glfw.terminate()

    with lock:
        print(f"[{args.login}] final: self trail={len(state['self_trail'])} points, "
              f"remotes={[(r['name'], len(r['trail'])) for r in state['remotes'].values()]}",
              flush=True)


if __name__ == "__main__":
    main()
