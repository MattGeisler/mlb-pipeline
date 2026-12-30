"""Trace a black-on-white silhouette into one simplified outline path.

Pure Python + PIL (no numpy on burrow). Steps: threshold; flood the
background in from the border, so anything it cannot reach - the figure
and any gap enclosed inside it - becomes figure; keep the largest
component; walk its outer boundary (Moore neighbour); simplify with
Ramer-Douglas-Peucker.
"""
import json
import sys
from collections import deque

from PIL import Image

src, out = sys.argv[1], sys.argv[2]
EPS = float(sys.argv[3]) if len(sys.argv) > 3 else 1.2

im = Image.open(src).convert("L")
W, H = im.size
dark = [v < 128 for v in im.getdata()]

# 1. Background: flood from every border pixel through non-dark pixels.
outside = [False] * (W * H)
q = deque()
for x in range(W):
    for y in (0, H - 1):
        i = y * W + x
        if not dark[i] and not outside[i]:
            outside[i] = True; q.append(i)
for y in range(H):
    for x in (0, W - 1):
        i = y * W + x
        if not dark[i] and not outside[i]:
            outside[i] = True; q.append(i)
while q:
    i = q.popleft(); x, y = i % W, i // W
    for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
        if 0 <= nx < W and 0 <= ny < H:
            j = ny * W + nx
            if not outside[j] and not dark[j]:
                outside[j] = True; q.append(j)
fig = [not o for o in outside]

# 2. Largest 4-connected component of the figure.
label = [0] * (W * H)
best, best_n, n_comp = 0, 0, 0
for s in range(W * H):
    if fig[s] and not label[s]:
        n_comp += 1; label[s] = n_comp; q = deque([s]); n = 0
        while q:
            i = q.popleft(); n += 1; x, y = i % W, i // W
            for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if 0 <= nx < W and 0 <= ny < H:
                    j = ny * W + nx
                    if fig[j] and not label[j]:
                        label[j] = n_comp; q.append(j)
        if n > best_n:
            best, best_n = n_comp, n


def inside(x, y):
    return 0 <= x < W and 0 <= y < H and label[y * W + x] == best


# 3. Moore-neighbour boundary trace from the top-most, left-most pixel.
start = next(i for i in range(W * H) if label[i] == best)
sx, sy = start % W, start // W
dirs = [(-1, 0), (-1, -1), (0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1)]
contour = [(sx, sy)]
cx, cy, back = sx, sy, 0          # came from the west
while True:
    for k in range(8):
        d = (back + 1 + k) % 8
        nx, ny = cx + dirs[d][0], cy + dirs[d][1]
        if inside(nx, ny):
            back = (d + 4) % 8
            cx, cy = nx, ny
            break
    else:
        break                      # isolated pixel
    if (cx, cy) == (sx, sy) and len(contour) > 2:
        break
    contour.append((cx, cy))


# 4. Ramer-Douglas-Peucker on the closed loop.
def rdp(pts, eps):
    if len(pts) < 3:
        return pts
    (x1, y1), (x2, y2) = pts[0], pts[-1]
    dx, dy = x2 - x1, y2 - y1
    norm = (dx * dx + dy * dy) ** 0.5 or 1.0
    far, idx = -1.0, 0
    for i in range(1, len(pts) - 1):
        px, py = pts[i]
        d = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / norm
        if d > far:
            far, idx = d, i
    if far <= eps:
        return [pts[0], pts[-1]]
    return rdp(pts[:idx + 1], eps)[:-1] + rdp(pts[idx:], eps)


sys.setrecursionlimit(100000)
half = len(contour) // 2
simple = rdp(contour[:half + 1], EPS)[:-1] + rdp(contour[half:] + [contour[0]], EPS)[:-1]
xs = [p[0] for p in contour]; ys = [p[1] for p in contour]
json.dump({"size": [W, H], "components": n_comp, "area": best_n,
           "boundary": len(contour), "points": simple,
           "bbox": [min(xs), min(ys), max(xs), max(ys)]}, open(out, "w"))
print("image %dx%d | components %d | figure %d px | boundary %d -> %d points | bbox %s"
      % (W, H, n_comp, best_n, len(contour), len(simple),
         [min(xs), min(ys), max(xs), max(ys)]))
