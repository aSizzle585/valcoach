"""Minimap: your position and facing, and your allies' and enemies' positions, from minimap crops.

Post-match only. Nothing here runs live; the recorder just saves the native minimap crop at 4 fps.

- `reference`: a map's minimap image as a "map floor" pyramid for matching.
- `geometry`:  the minimap ring (centre, radius) and mode (rotating? player centered?) from the
               crops alone, and the zoom (scale) found while registering against the map.
- `tracker`:   registers each crop against the map: rotation + translation, tracked frame to frame
               inside a window, re-found anywhere on the map when lost. One model serves all four
               minimap modes (rotate on/off x keep player centered on/off).
- `icons`:     your icon (non-centered modes, facing on fixed maps) and ally/enemy icons.
- `windows`:   which frames to track: windows around protected moments, live rounds only, alive only.
- `run`:       the post-match minimap job: rounds in parallel at below-normal priority, pausable.
"""
