# IoT floor-plan home view (v1)

Page: `/floorplan.html` on the IoT dashboard (Pi `localhost:8780`). Linked from the dashboard header.
Built for a wall-mounted iPad: full-screen dark layout, large touch targets, standalone-capable
(manifest `floorplan.webmanifest` + `apple-mobile-web-app-capable`). Add it from Safari with
Share → Add to Home Screen. It uses the dashboard's existing access; no new auth path.

## Files
- `iot/floorplan.html`: the page (static, served by `server.py` like `index.html`).
- `iot/floorplan.json`: the editable layout config.
- `iot/floorplan.webmanifest`: standalone/iPad manifest.
- `iot/tests/test_floorplan.py`: config + page tests.

## Behaviour
- Each device is a marker in its room. The marker fill shows the live colour (`status.rgb`) when on, grey when off,
  and a dashed red ring with "offline" when the device can't be reached.
- **Tap** a marker to toggle it: on → `off`, off/offline → `default_on_color` (default `warm`) through `POST /api/control`.
- **Long-press** (or right-click) a marker to open the control sheet: On, Off, and colour presets (plugs/switches show On/Off only).
- **Tap a room name** to open the same sheet for every supported device in that room.
- State refreshes every `poll_seconds` (default 20) from `GET /api/devices?status=1`, after every action, and when the page becomes visible again.
- Devices with `"supported": false` (the Tuya garage bulbs) are greyed out and labelled with their `note`
  ("not supported yet (Tuya)"). They never send control requests.

## Editing the layout (`floorplan.json`)
- `canvas`: coordinate space, default `{"width": 1200, "height": 800}`.
- `rooms[]`: `id`, `label`, `x`, `y` (top-left), `w`, `h`, optional `outdoor` (dashed outline), optional `fill`.
- `devices[]`: `id` (must match the device id in `bulbs.json` / `GET /api/devices`), `room`, `x`, `y` (marker centre,
  canvas units), optional `label`, optional `supported: false` and `note`.
- Top level: `title`, `poll_seconds`, `default_on_color`, `background`.
- Save the file and reload the page. No restart is needed because the page and config are static files.

## Swapping in a real floor plan or scan later
1. Put the image in `iot/` (for example `iot/floorplan-bg.png`, or an SVG export). A photo of the plan, a Polycam/RoomPlan
   export rendered to PNG, or an SVG all work.
2. In `floorplan.json`, set `"background": {"image": "floorplan-bg.png", "opacity": 0.55, "fit": "contain"}`.
   `fit` can be `contain`, `cover` or `stretch`.
3. Set `canvas` to the image's aspect ratio (for example 1600x1000 for a 16:10 image).
4. Move and resize the `rooms` rectangles to trace the real rooms, then place each device `x`/`y` where it is.
   Room fills become semi-transparent over a background image (override per room with `fill_opacity`).
5. Reload `/floorplan.html`.

The marker and control layer is deliberately separate from the drawing, so the parked 3D view (v2) can reuse the same
device list, state mapping and `/api/control` calls.

## Listing-based approximate layout (2026-12-24)
The layout in `floorplan.json` is **approximate, based on listing** data for 316 Dania St, Lehigh Acres, FL 33936
(Zillow zpid 45546232 and Redfin home 61871416). Neither listing has a floor plan image or room dimensions, so room
positions are inferred from the listing photos (front, screened entry, back lanai, aerial), the MLS remarks and the
facts (3 bed / 2 bath, split bedrooms, attached 2-car garage, lot 103x103 ft, faces west). The page footer shows
`layout_note` ("Approximate, based on listing") plus `orientation`.

Guesses, not from the listing:
- The plant lights are placed on the back lanai (`location_guess: true`). The listing photos show potted plants along the back wall.
- The office is placed in the back-left bedroom position. The listing does not name an office.
- Bedroom, dining/kitchen and back yard blocks are context only and have no devices.

New optional config keys: `layout_note`, `layout_sources`, `orientation`, `min_marker_spacing`, `location_guess`.
`iot/tests/test_floorplan.py` checks minimum marker spacing and that marker/label boxes don't overlap each other,
room titles, room bounds or the canvas.
