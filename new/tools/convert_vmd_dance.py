#!/usr/bin/env python3
"""Convert MMD VMD motion (科目三 连招版) to VRMA for the Astra companion.

The converter samples VMD bone tracks at 30 FPS, remaps standard MMD bone names
to VRM humanoid bones and solves the MMD leg-IK targets as a two-bone leg IK.
Coordinates: MMD is left-handed (faces -Z); VRMA template is right-handed
(+X character-left, +Y up, +Z forward).  Reflection Z maps one to the other;
quaternions map as (-qx, -qy, qz, w).
"""
import bisect
import json
import math
import struct
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
VMD_PATH = Path(
    '/home/alex/Downloads/科目三动作数据包 Motion＆Camera/科目三 连招版.vmd')
TEMPLATE = ROOT / 'assets/animations/astra/Idle.vrma'
OUT_PATH = ROOT / 'assets/animations/dance/科目三 连招版.vrma'
MMD_SCALE = 0.08  # 1 MMD unit ~= 8 cm


def qnorm(q):
    n = math.sqrt(sum(float(x) * x for x in q))
    if n < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return tuple(float(x) / n for x in q)


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def qinv(q):
    x, y, z, w = q
    return (-x, -y, -z, w)


def qconj_s(q):
    """Map an MMD quaternion into VRMA template axes (Z reflection)."""
    x, y, z, w = q
    return qnorm((-x, -y, z, w))


def qslerp(a, b, t):
    a = qnorm(a)
    b = qnorm(b)
    d = sum(float(x) * float(y) for x, y in zip(a, b))
    if d < 0.0:
        b = tuple(-x for x in b)
        d = -d
    if d > 0.9995:
        return qnorm(tuple(a[i] + (b[i] - a[i]) * t for i in range(4)))
    th = math.acos(max(-1.0, min(1.0, d)))
    s = math.sin(th)
    wa = math.sin((1.0 - t) * th) / s
    wb = math.sin(t * th) / s
    return qnorm(tuple(a[i] * wa + b[i] * wb for i in range(4)))


def q_from_to(a, b):
    """Minimal rotation taking unit vector a to unit vector b (xyzw)."""
    a = a / max(1e-12, np.linalg.norm(a))
    b = b / max(1e-12, np.linalg.norm(b))
    d = float(np.dot(a, b))
    if d > 0.9999995:
        return (0.0, 0.0, 0.0, 1.0)
    if d < -0.9999995:
        axis = np.cross(a, np.array([1.0, 0.0, 0.0]))
        if np.linalg.norm(axis) < 1e-5:
            axis = np.cross(a, np.array([0.0, 0.0, 1.0]))
        axis = axis / np.linalg.norm(axis)
        return (float(axis[0]), float(axis[1]), float(axis[2]), 0.0)
    c = np.cross(a, b)
    q = np.array([c[0], c[1], c[2], 1.0 + d], dtype=float)
    q /= np.linalg.norm(q)
    return tuple(float(x) for x in q)


def qrot(q, v):
    """Rotate vector v (np array) by quaternion q (xyzw)."""
    x, y, z, w = q
    u = np.array([x, y, z], dtype=float)
    v = np.asarray(v, dtype=float)
    return v + 2.0 * np.cross(u, np.cross(u, v) + w * v)


def parse_vmd(path):
    b = Path(path).read_bytes()
    if not b.startswith(b'Vocaloid Motion Data 0002'):
        raise ValueError('not a VMD 0002 motion')
    off = 30 + 20  # header + model name
    n, = struct.unpack_from('<I', b, off); off += 4
    raw = {}
    for _ in range(n):
        name = b[off:off + 15].split(b'\0')[0].decode('shift_jis', 'replace')
        off += 15
        frame, = struct.unpack_from('<I', b, off); off += 4
        pos = struct.unpack_from('<3f', b, off); off += 12
        quat = struct.unpack_from('<4f', b, off); off += 16
        off += 64  # interpolation curve
        raw.setdefault(name, []).append((int(frame), tuple(pos), tuple(quat)))
    # Morph section (unused), then camera/light/shadow/IK counts.  We only need
    # the bone section, but validate the header length lightly.
    tracks = {}
    for name, keys in raw.items():
        keys.sort(key=lambda x: x[0])
        tracks[name] = {
            'frames': np.array([k[0] for k in keys], dtype=float),
            'pos': np.array([k[1] for k in keys], dtype=float),
            'quat': np.array([qnorm(k[2]) for k in keys], dtype=float),
        }
    return tracks


def sample_track(tracks, name, frame):
    tr = tracks.get(name)
    if not tr:
        return np.zeros(3), (0.0, 0.0, 0.0, 1.0)
    fs = tr['frames']
    if frame <= fs[0]:
        p = tr['pos'][0]
        q = tuple(tr['quat'][0])
    elif frame >= fs[-1]:
        p = tr['pos'][-1]
        q = tuple(tr['quat'][-1])
    else:
        i = bisect.bisect_right(fs, frame) - 1
        f0, f1 = fs[i], fs[i + 1]
        t = 0.0 if f1 == f0 else (frame - f0) / (f1 - f0)
        p = tr['pos'][i] * (1.0 - t) + tr['pos'][i + 1] * t
        q = qslerp(tr['quat'][i], tr['quat'][i + 1], t)
    return np.asarray(p, dtype=float), qnorm(q)


def load_template():
    b = TEMPLATE.read_bytes()
    jl, = struct.unpack_from('<I', b, 12)
    return json.loads(b[20:20 + jl])


# VRM humanoid names directly mapped from MMD local rotation tracks.
DIRECT_MAP = {
    '上半身2': 'chest',
    '首': 'neck',
    '頭': 'head',
    '左腕': 'leftUpperArm', '右腕': 'rightUpperArm',
    '左ひじ': 'leftLowerArm', '右ひじ': 'rightLowerArm',
    '左手首': 'leftHand', '右手首': 'rightHand',
    '左親指０': 'leftThumbMetacarpal', '左親指１': 'leftThumbProximal', '左親指２': 'leftThumbDistal',
    '右親指０': 'rightThumbMetacarpal', '右親指１': 'rightThumbProximal', '右親指２': 'rightThumbDistal',
    '左人指１': 'leftIndexProximal', '左人指２': 'leftIndexIntermediate', '左人指３': 'leftIndexDistal',
    '右人指１': 'rightIndexProximal', '右人指２': 'rightIndexIntermediate', '右人指３': 'rightIndexDistal',
    '左中指１': 'leftMiddleProximal', '左中指２': 'leftMiddleIntermediate', '左中指３': 'leftMiddleDistal',
    '右中指１': 'rightMiddleProximal', '右中指２': 'rightMiddleIntermediate', '右中指３': 'rightMiddleDistal',
    '左薬指１': 'leftRingProximal', '左薬指２': 'leftRingIntermediate', '左薬指３': 'leftRingDistal',
    '右薬指１': 'rightRingProximal', '右薬指２': 'rightRingIntermediate', '右薬指３': 'rightRingDistal',
    '左小指１': 'leftLittleProximal', '左小指２': 'leftLittleIntermediate', '左小指３': 'leftLittleDistal',
    '右小指１': 'rightLittleProximal', '右小指２': 'rightLittleIntermediate', '右小指３': 'rightLittleDistal',
}


def template_rest_positions(tpl):
    nodes = tpl['nodes']
    parent = [-1] * len(nodes)
    for i, n in enumerate(nodes):
        for c in n.get('children', []) or []:
            parent[c] = i
    world = {}
    def get(i):
        if i in world:
            return world[i]
        t = np.array(nodes[i].get('translation', [0, 0, 0]), dtype=float)
        if parent[i] >= 0:
            t = t + get(parent[i])
        world[i] = t
        return t
    hb = tpl['extensions']['VRMC_vrm_animation']['humanoid']['humanBones']
    return {name: get(info['node']) for name, info in hb.items()}


def solve_leg(hips_pos, hips_q, rest, side, ik_offset):
    left = side == 'left'
    upper_name = 'leftUpperLeg' if left else 'rightUpperLeg'
    # Rest joint positions from the VRMA template (all normalized rest quats identity).
    hip_local = rest[upper_name] - rest['hips']
    knee_local = rest['leftLowerLeg' if left else 'rightLowerLeg'] - rest[upper_name]
    ankle_local = rest['leftFoot' if left else 'rightFoot'] - rest['leftLowerLeg' if left else 'rightLowerLeg']
    H = hips_pos + qrot(hips_q, hip_local)
    L1 = float(np.linalg.norm(knee_local))
    L2 = float(np.linalg.norm(ankle_local))
    # IK bone translations are offsets from the MMD rest IK position, in MMD units.
    off = np.array([ik_offset[0], ik_offset[1], -ik_offset[2]], dtype=float) * MMD_SCALE
    A = rest['leftFoot' if left else 'rightFoot'] + off

    v = A - H
    d = float(np.linalg.norm(v))
    maxd = L1 + L2 - 1e-4
    mind = abs(L1 - L2) + 1e-4
    if d < 1e-6:
        v = np.array([0.0, -1.0, 0.0]); d = 1.0
    n = v / d
    dc = max(mind, min(maxd, d))
    # Recompute endpoint if clamped: keep target if reachable, else clamp along n.
    Ae = H + n * dc
    v = Ae - H
    d = dc
    a = (L1 * L1 - L2 * L2 + d * d) / (2.0 * d)
    h = math.sqrt(max(0.0, L1 * L1 - a * a))
    # Knees point forward (+Z), with a little outward component for a natural stance.
    pole = np.array([0.10 if left else -0.10, 0.0, 1.0], dtype=float)
    p = pole - n * float(np.dot(pole, n))
    pn = float(np.linalg.norm(p))
    if pn < 1e-6:
        p = np.array([0.0, 0.0, 1.0])
        pn = 1.0
    p /= pn
    K = H + n * a + p * h
    u0 = knee_local / L1
    l0 = ankle_local / L2
    q_upper = q_from_to(u0, (K - H) / L1)
    q_lower = q_from_to(l0, (Ae - K) / L2)
    return q_upper, q_lower, Ae


def convert(vmd_path, out_path):
    tracks = parse_vmd(vmd_path)
    tpl = load_template()
    nodes = tpl['nodes']
    node_index = {n['name']: i for i, n in enumerate(nodes)}
    rest = template_rest_positions(tpl)
    max_frame = 0
    for tr in tracks.values():
        max_frame = max(max_frame, int(tr['frames'][-1]))
    # Generate keys at 30 FPS, plus the exact last frame.
    frames = list(range(0, max_frame + 1))
    times = np.array([f / 30.0 for f in frames], dtype=float)
    n = len(frames)
    # Map humanoid name -> node index; animation needs a track for every template node.
    hb = tpl['extensions']['VRMC_vrm_animation']['humanoid']['humanBones']
    rot = {name: np.zeros((n, 4), dtype=float) for name in hb}
    for name in hb:
        rot[name][:, 3] = 1.0
    hips_trans = np.zeros((n, 3), dtype=float)
    rest_hips = rest['hips']

    def local_q(name, frame):
        _, q = sample_track(tracks, name, frame)
        return qconj_s(q)

    for fi, frame in enumerate(frames):
        # Root / torso.
        q_waist = local_q('腰', frame)
        q_lower = local_q('下半身', frame)
        q_upper = local_q('上半身', frame)
        hips_q = qmul(q_waist, q_lower)
        spine_q = qmul(qinv(q_lower), q_upper)  # waist cancels in VRM chain
        rot['hips'][fi] = hips_q
        rot['spine'][fi] = spine_q
        rot['chest'][fi] = local_q('上半身2', frame)
        rot['upperChest'][fi] = (0.0, 0.0, 0.0, 1.0)
        rot['neck'][fi] = local_q('首', frame)
        rot['head'][fi] = local_q('頭', frame)

        # Center + groove translations (MMD -> VRMA axes).
        pc, _ = sample_track(tracks, 'センター', frame)
        pg, _ = sample_track(tracks, 'グルーブ', frame)
        delta_mmd = pc + pg
        p = np.array([delta_mmd[0], delta_mmd[1], -delta_mmd[2]], dtype=float) * MMD_SCALE
        hips_pos = rest_hips + p
        hips_trans[fi] = hips_pos

        # Shoulders: 肩P is the parent helper of 肩.
        for side_mmd, side_vrm in (('左', 'left'), ('右', 'right')):
            qp = local_q(side_mmd + '肩P', frame)
            qs = local_q(side_mmd + '肩', frame)
            rot[side_vrm + 'Shoulder'][fi] = qmul(qp, qs)
            rot[side_vrm + 'UpperArm'][fi] = local_q(side_mmd + '腕', frame)
            rot[side_vrm + 'LowerArm'][fi] = local_q(side_mmd + 'ひじ', frame)
            rot[side_vrm + 'Hand'][fi] = local_q(side_mmd + '手首', frame)

        # Fingers / remaining directly mapped local tracks.
        for mmd_name, vrm_name in DIRECT_MAP.items():
            rot[vrm_name][fi] = local_q(mmd_name, frame)

        # Legs: solve MMD leg IK targets into FK rotations.
        for side_mmd, side_vrm in (('左', 'left'), ('右', 'right')):
            off_ik, _ = sample_track(tracks, side_mmd + '足ＩＫ', frame)
            q_upper_g, q_lower_g, _ = solve_leg(hips_pos, hips_q, rest, side_vrm, off_ik)
            rot[side_vrm + 'UpperLeg'][fi] = qmul(qinv(hips_q), q_upper_g)
            rot[side_vrm + 'LowerLeg'][fi] = qmul(qinv(q_upper_g), q_lower_g)
            _, q_toe = sample_track(tracks, side_mmd + 'つま先ＩＫ', frame)
            q_foot_g = qconj_s(q_toe) if tracks.get(side_mmd + 'つま先ＩＫ') else (0.0, 0.0, 0.0, 1.0)
            rot[side_vrm + 'Foot'][fi] = qmul(qinv(q_lower_g), q_foot_g)
            rot[side_vrm + 'Toes'][fi] = (0.0, 0.0, 0.0, 1.0)

    # Fix quaternion signs for continuous playback.
    for name in rot:
        arr = rot[name]
        for i in range(1, n):
            if float(np.dot(arr[i], arr[i - 1])) < 0.0:
                arr[i] = -arr[i]
        # Normalize.
        lens = np.linalg.norm(arr, axis=1, keepdims=True)
        lens[lens < 1e-9] = 1.0
        rot[name] = arr / lens

    # Write VRMA using the same node layout/JSON structure as the existing clips.
    rotations_by_node = np.zeros((len(nodes), n, 4), dtype=np.float32)
    # Initialize non-humanoid helper nodes to identity.
    rotations_by_node[:, :, 3] = 1.0
    for name, info in hb.items():
        rotations_by_node[info['node']] = rot[name].astype(np.float32)

    bin_parts = []
    bufferViews = []
    accessors = []
    offset = 0

    def add_view(acc_dict, arr):
        nonlocal offset
        raw = np.ascontiguousarray(arr, dtype=np.float32).tobytes()
        bufferViews.append({'buffer': 0, 'byteOffset': offset, 'byteLength': len(raw)})
        bin_parts.append(raw)
        offset += len(raw)
        acc_dict['bufferView'] = len(bufferViews) - 1
        accessors.append(acc_dict)

    t32 = np.ascontiguousarray(times, dtype=np.float32)
    add_view({
        'componentType': 5126, 'count': int(len(t32)), 'type': 'SCALAR',
        'min': [float(t32[0])], 'max': [float(t32[-1])],
    }, t32)
    for i in range(len(nodes)):
        add_view({'componentType': 5126, 'count': int(n), 'type': 'VEC4'}, rotations_by_node[i])
    add_view({'componentType': 5126, 'count': int(n), 'type': 'VEC3'}, hips_trans.astype(np.float32))

    channels = []
    samplers = []
    for i in range(len(nodes)):
        channels.append({'sampler': len(samplers), 'target': {'node': i, 'path': 'rotation'}})
        samplers.append({'input': 0, 'interpolation': 'LINEAR', 'output': i + 1})
    channels.append({'sampler': len(samplers), 'target': {'node': node_index['hips'], 'path': 'translation'}})
    samplers.append({'input': 0, 'interpolation': 'LINEAR', 'output': len(nodes) + 1})

    binc = b''.join(bin_parts)
    j = {
        'asset': tpl['asset'],
        'extensionsUsed': tpl['extensionsUsed'],
        'extensions': tpl['extensions'],
        'scene': tpl['scene'],
        'scenes': tpl['scenes'],
        'nodes': nodes,
        'animations': [{'name': '科目三 连招版', 'channels': channels, 'samplers': samplers}],
        'buffers': [{'byteLength': len(binc)}],
        'bufferViews': bufferViews,
        'accessors': accessors,
    }
    jb = json.dumps(j, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    while len(jb) % 4:
        jb += b' '
    total = 12 + 8 + len(jb) + 8 + len(binc)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open('wb') as f:
        f.write(struct.pack('<4sII', b'glTF', 2, total))
        f.write(struct.pack('<II', len(jb), 0x4E4F534A)); f.write(jb)
        f.write(struct.pack('<II', len(binc), 0x004E4942)); f.write(binc)
    print(f'WROTE {out_path}: {n} keys, {times[-1]:.3f}s, {total} bytes')


if __name__ == '__main__':
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else VMD_PATH
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT_PATH
    convert(src, dst)
