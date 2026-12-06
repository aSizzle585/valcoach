# Game settings

**No game settings are required.** Open ValCoach, then play Valorant the way you always do. ValCoach adapts to your settings, so you don't have to change anything for it.

## What ValCoach works out by itself

During the first rounds of your first match, ValCoach looks at your screen and detects:

| What | How it's detected | Where it's used |
|---|---|---|
| Screen size and black bars (16:9, 16:10, 21:9, 32:9) | the picture's edges are found inside any black bars | all HUD reading works on fractions of the 16:9 picture, at native resolution |
| HUD layout and scale | the round timer, scores, team portraits and kill feed are located by their shapes and colours | which part of the screen each reader looks at |
| Minimap mode: rotating or fixed | whether the map turns while your icon stays still | how position and facing are tracked |
| Minimap mode: player centered or not | whether your icon stays at one spot | same |
| Minimap size and zoom | the map is matched against Riot's map image at different scales | turning minimap pixels into map positions |
| Which monitor the game is on | the monitor showing the game | what gets recorded |

The detected layout is saved, so later matches start with it straight away. If a later match looks different (you changed resolution or HUD settings), ValCoach detects it again.

## When detection fails

If ValCoach can't find the HUD (an unusual mod, an extreme HUD scale, a screen it hasn't seen), it falls back to a one-time manual step: it shows a screenshot from your last match and asks you to click the round timer and the minimap. That's the only time you'd ever be asked. ValCoach still records in the meantime, so the match isn't lost.

## Supported minimap modes

All combinations are supported:

| Rotate | Keep player centered | How ValCoach tracks you |
|---|---|---|
| on | on | after the match, each minimap crop is matched against the map image to recover your position and facing (the direction the map is turned) |
| on | off | as above, plus your icon's position on the minimap |
| off | on | the map's offset gives your position; your icon's arrow or vision cone gives facing |
| off | off | your icon's position on the static map gives position directly; the arrow or vision cone gives facing |

Fixed, uncentered minimaps are the easiest to track. Rotating, centered ones take more computation after the match, but nobody needs to change their settings for ValCoach.

## Things that help (all optional)

- **Valorant's FPS counter** doesn't matter either way. It's only used by a development tool.
- **Colourblind modes and enemy highlight colours** are detected from the kill feed and portraits. Very unusual colour choices may need the fallback step once.
