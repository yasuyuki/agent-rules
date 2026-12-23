# Verified feature scope

| Behavior | Entry point | Recipe |
| --- | --- | --- |
| Select a playlist occurrence, request removal, and request Undo with the returned identity | Real Svelte UI in Chromium, synthetic Tauri IPC | [Playlist removal and Undo](playlist-undo.md) |
| Delete the playlist shown as the playback source from its menu, with the switch note and an in-dialog failure | Real Svelte UI in Chromium, synthetic Tauri IPC | [Source playlist deletion](playlist-delete.md) |

Other playlist operations, library tags, native persistence and restart, audio
output, OS dialogs, Android controls, and Windows WebView2 are not-run.

Major user-facing UI surfaces added since `1a3d3f2` remain outside this recipe
and are `not-run`: the three-tab shell and dock (`src/App.svelte`), search
entry (`src/components/SearchEntry.svelte`), track detail panel
(`src/components/TrackPanel.svelte`), tag editor
(`src/components/TagEditor.svelte`), playlist management and duration display
(`src/components/Playlists.svelte`), play history
(`src/components/History.svelte`), Up next in the dock
(`src/components/Dock.svelte`), and the analysis reset menu item
(`src/components/OverflowMenu.svelte`).
