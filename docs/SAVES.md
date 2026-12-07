# Save sync

A game's save files are backed up to the server and follow you between machines. Each upload is filed under the machine it
came from, and a newer save from another machine is brought over, so you can pick up a game where you left it. The server
keeps the last three versions from each machine (the server's administrator can change that number, 1 to 20) and lists them under the game's Files > Saves tab. A version can be
downloaded, and a zip can be uploaded by hand.

Save sync can be switched off for all games in Settings or for one game in its Options.

## Where the saves are found

- Usually inside the game's Wine prefix, the `pfx/` folder MOG gives the launcher.
- For a game without that folder it falls back to the Faugus entry with that executable, the Steam
  shortcut's compatdata, the environment of the running game, or the default of Wine and umu. When none of those tells, you
  are asked to pick one. This only says where to look; it does not change how the game starts.
- Only the Documents, Saved Games, AppData, ProgramData and Public folders of the prefix are looked at, plus files the game
  wrote in its own folder. Caches, logs and system folders are skipped. If the prefix is shared with other programs, you
  tick which folders are this game's.
- What MOG itself puts in a game's folder is never taken for a save, whichever installer it came from (the game's own, a
  patch or DLC installed later, a reinstall). The client keeps the server's list of every install's files and also looks at
  the folder before and after an install. Mods you add by hand are not known to MOG and can be mistaken for saves.
- On Windows only the files in the game's own folder are covered for now (a game added from outside MOG is read from the real profile too).

## When it syncs

- **At startup** (Settings > General > "Check saves at startup", on by default): every game is looked over. What changed
  here is sent; a newer version from another machine is put back when nothing changed here (what it replaces is backed up
  first). When both sides changed nothing is overwritten, you are told, and the choice is offered when the game is started
  from MOG.
- **When the game ends** (started from MOG, its desktop entry or its Steam shortcut), when MOG opens (for games started by
  hand), on Options > Saves... > "Back up saves now" and when the game is uninstalled.
- **Before the game starts**: a newer save from another machine is offered when started from MOG, after an install, and
  under Options > Saves... > "Restore a saved version...". A game with several versions (see "Versions of one game" below)
  is one game for its saves: the list shows the saves of the version installed here first and then those of the other versions,
  marked with that version's name in brackets, and the newest save of another version is offered like one of another machine,
  even when this computer made it.
- **Offline** (the server cannot be reached, or Offline mode was chosen, see [GUI.md](GUI.md)): nothing is sent and no save
  question is asked before a game starts. A backup that was due is left as it is, marked "waiting for the server" in the game's
  last check, and you are told. Nothing is changed in the baseline, so when the server is back the next look over the saves
  finds what changed and sends it, even with "Check saves at startup" off. A game started from Steam or the desktop checks
  the server for a few seconds first and goes on without it.
- A restore never replaces a file without first copying it to a backup (`saves/<game id>/backups` in the client's data
  folder).

## Versions of one game

The versions of a title (two installers of one game, a GOG and a Steam copy, a game IGDB does not know that was tied to its other
entry in the web interface) are one game for the person playing it. Each version backs its saves up under its own entry
and the server lists all of them together, so what you saved with one version can be put into another. Nothing is merged or
moved: a version split off from the title (a wrong IGDB match corrected) gets back only the saves it made.

## Saves waiting for a new game

Saves from another machine wait for a prefix the game has not made yet (a game just installed). They are put in as soon as
the launcher has made it, while the game starts. If you do not see them in the game, close it and start it again.

Until they are in, nothing is backed up from this machine: a game's first run writes files of its own, and sending them would
replace the waiting saves as the newest version. "Back up saves now" still does it.

## Games started outside MOG

A game started from its shortcut or Steam calls the client when it is installed:

- **Before it starts**: puts back a restore that was waiting and takes a newer save another machine left. When the saves
  changed here too, a small window asks: use it, keep this machine's, or ask next time (Enter, a click or A answer; Esc or
  B leaves it for next time).
- **When it ends**: backs the saves up behind a small window (Settings > General > "Show a window when saving").

The shortcut finds the client through a file MOG writes in its config folder (`client-path`) at every start, so a moved or
renamed client is found again after one start from its new place. Without a client the game starts as usual. On Windows the
shortcut runs a `.cmd` next to the game that starts it, waits for it and then backs the saves up.

## Games from outside MOG

A game that is already on this computer, from itch.io or anywhere else, can have its saves synced: user menu > **Add local game**.
The game's folder and its prefix stay where they are; MOG only records them. Its launch script, `.desktop` file and
icon are kept in MOG's data folder (`imports/<game id>`), never in the game's folder, which another program may rewrite.

- **A game MOG had already**: a folder that sits in an install folder or has MOG's icon, named like a game of the server that has
  no folder here, is that MOG game again (see "Games found in the install folders" in INSTALLING.md): none of the questions
  below are asked, and it is not a game from outside MOG.
- **What it is made for**: Windows, Linux or macOS, found from the programs in the folder and confirmed by you. A Windows game
  needs a Wine prefix everywhere but on Windows, where it is read from your real profile (Documents, Saved Games, AppData).
- **The name**: filled in from the folder's name. If MOG Server has a game with a name like it, you pick it (so a second computer
  joins the first one's saves instead of making a copy) or add a new one; the new entry is shown on the server with a green
  corner and a floppy disk until files for it are added, and a scan that finds a folder named like it takes the entry over.
- **The library**: for a new entry you pick which library of MOG Server it is listed under, or **New Library...** (a name and the
  folder as the server sees it; administrators only). It is only a label: MOG never writes into a library's
  folder, and a scan that finds the game's folder there makes it an ordinary game.
- **The executable**: once it is added you are asked which file starts the game, with the same shortcuts questions as after an
  install; Back leaves it for later (**Add a launcher...** on the game's page).
- **The prefix of a Windows game** (not on Windows): **Browse Prefix** picks the one the game runs in, **New Prefix** makes one
  for it (in the game's folder, **In MOG Library** or where you say; the launcher creates it the first time the game starts, so
  you pick the game's executable too). In MOG Library makes `<install folder>/<game name>/pfx`, as a game MOG installs would have
  it, with nothing but the prefix in it (the game stays where it is): it asks which install folder when there are several, and
  only offers the ones that are connected. A folder picked by hand that is not called `pfx` is offered a `pfx` made inside it
  (Yes is the default and No, in red, keeps the folder as picked). Do not pick a Default prefix (`~/.wine`, umu's `umu-default`, a folder called `default`): other games
  run in it and their saves are in it too, so such a prefix is marked in the list and asks again. A new prefix starts empty: the
  saves the game already has may be in the prefix it uses now, and the warning says so.
- **The saves' folders**: the places that look like the game's saves, the ones named like the game first, ticked. They are in the
  prefix or the profile (Windows), below `~/.config`, `~/.local/share`, `~/Documents` (and `~/Library` on macOS) or inside the
  game's own folder (a `saves` folder, `*.sav`). Your own name never counts as the game's: a folder named like you is not
  taken for its saves, even when the game sits in your home folder. Change them later under Options > Saves... > **Choose the saves' folders...**.
- **The first sync takes every file in those folders**, not only what the game writes while it runs: with eight saves of which one
  is touched, all eight are on the server and in every later version. When another computer already left saves, the one with
  the older ones is asked: use the server's (what is here is copied to a backup first) or keep this computer's and send it.
- **Playing**: choose the executable (**Add a launcher...**) and the game gets its Play button, desktop entry and Steam
  shortcut like any MOG game, with the saves restored before it starts and backed up when it ends. Without one, the saves are
  looked over when MOG starts and with Options > Saves... > Back up saves now.
- **Remove from MOG** forgets the game on this computer (after a last backup); it never deletes the folder or the prefix, and the
  saves stay on the server. **Move into MOG...** is the other way: it moves the folder, and the prefix if you say so, into the
  install folder and makes it an ordinary MOG game. It deletes them from where they were, which breaks whatever else started
  the game from there unless you ask for **Leave a link**: a symbolic link is left in the old place of the folder (and of the
  prefix, when it is moved too). Moving a prefix that is a Default or shared one takes the other games' data with it: it asks twice.
  A folder that is already in the install folder with no game in it (empty, or holding only this game's prefix) is taken over.
  The game's own files go into a folder named for the game inside its folder, apart from MOG's (the prefix, the launch files,
  the icon), as in any MOG game; one that is in a folder of its own already stays as it is. MOG remembers where the game was:
  **Put it back...** (in the game's options, for a game moved this way) returns the folder, and the prefix if it was moved,
  to that place, takes the link left there away, and makes it a game added from outside MOG again. It refuses a place that is
  taken by something else, and a prefix made after the move stays where it is.
- **Games started from a Flatpak app** (itch's, for one): Flatpak moves a game's `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME` to
  `~/.var/app/<app id>/config`, `.../data` and `.../.local/state`, so its saves are not in `~/.config`. A folder named like the game in
  the folders of an app is offered with "(Flatpak: app id)", and ticking it records the app for the game. The saves keep the usual keys
  (`xdg-config/...`), so another computer where the game runs outside Flatpak finds them in its `~/.config`. A game cannot save in two
  places: ticking folders of the real home and of an app together is refused. While it is on, MOG starts the game (Play, the desktop
  entry, the Steam shortcut) with the app's folders, so it finds the saves and settings it left under the app; Linux Options >
  **Flatpak sandbox** switches this off.
- **A game with its own XDG folders** (Linux Options > **Game's own XDG folders**, off by default): the three variables point to
  `xdg/config`, `xdg/data` and `xdg/.local/state` in the game's folder, and the `xdg-*` keys are looked for and put back there, the
  way they are for a Flatpak app's folders (the switch wins over the Flatpak one). MOG does not move or copy files between them and
  the usual `~/.config` and `~/.local/share`, in either direction: that is up to the person. Only for Linux games: a Windows game's engine
  (umu, Proton) reads these variables for itself.
- macOS is implemented but has not been tried on a Mac.

## Games an external launcher keeps up to date

A game installed by Quiver Launcher or Recomp Launcher (see "External launchers" in GUI.md) is a game from outside MOG whose folder is rewritten by
its launcher, several times a day: shaders, recompiled files, the program itself. So its saves are **exactly the places named**
and nothing else in the folder, however new or changed a file there is (**listed saves**):

- The places are the ones MOG knows for the port, or the ones you tick under Options > Saves... > **Choose the saves' folders...**.
  Known today: Zelda 64: Recompiled, in `~/.config/Zelda64Recompiled/saves` (`%LOCALAPPDATA%\Zelda64Recompiled\saves` on
  Windows), or in the game's own `saves` folder when `portable.txt` is next to its program (Quiver adds it for some ports);
  Soulcalibur II Recomp, in `~/.local/share/Soulcalibur II/saves` (not the logs and ini files beside it). A
  port MOG does not know has no saves until you name them; the folders it wrote to during a session are offered then.
- A file in the game's folder that is not in a named place is never taken for a save, and the server's list of save places for
  the title is not added to yours.
- What would go up is checked before the archive is made: more than 512 MiB (what the server takes) is refused with the folders
  that weigh most, so a wrongly ticked folder of recompiled files stops at once instead of becoming gigabytes of saves.
- **Recomp Launcher** says where each game writes its saves: the place it set or you chose there, and the ones the game's developer
  lists (`{install}`, `{data}` is `{install}/recompdata`, `{local}`, `{config}`, `{documents}`, `{home}`; a `*` names the files
  it matches today). MOG takes what it can name without guessing; a place it cannot (`{pad}`, a folder outside your own) is left out.
  Where a game lists places with an `if` (the places of its earlier and later versions), the launcher keeps the first that exists; MOG
  takes the one **written last** of those that exist, so an old place an earlier version left is not taken for the saves. A game the
  catalog says nothing of is read from the project's own file that the launcher kept.
- **The places a launcher names are put on the server's whitelist** of the game (Define saves: "Always back it up"), as it names them
  (a `*` stays a pattern), once and whenever it names a new one: the server and your other computers know them, and a backup never
  leaves them out as a cache or a log file. This holds for Quiver's known ports too.

## Where a save came from

A port or recompilation can write saves that another port, or the original game, cannot read (this is not known for each game).
So each game of an external launcher is its own entry on MOG Server, a version of the original game's title, and each save it
sends carries where it came from: the launcher, the port's own name and its version (`Recompia 0.21.0`), while the game is listed
under its real name.

- The list of saves shows it (`desktop [Recompia 0.21.0]: 2026-12-01 14:00 (quit, 3 files)`).
- When a save is about to be put in (the newer one at the start, the ones offered after an install, the conflict when a game is
  added, **Restore a save...**) and it came from another port or from another version of the game, MOG says so first and asks.
  What it replaces is copied to a backup either way. Saves of the same port, whatever its version, and saves with no origin
  (made before this, or by a game that is not a port) are put in as always.

## Games that run in the browser

Some games are a web page served from a small program on this computer (`http://127.0.0.1:41765`, say) and keep their progress in
the browser's own storage. That storage is a database shared with every site in your browser, so there is nothing of the game's to
back up. MOG gives such a game a browser profile of its own instead (Linux, and a Chromium-based browser: Chrome, Chromium, Brave,
Edge, Vivaldi, also as a Flatpak).

- **How MOG knows**: the game's folder holds a launcher that names an address on this computer with a fixed port, takes an option
  to start without opening the browser (`--no-browser`, `--no-open`) and has an `index.html` to serve. Nothing is changed until you
  answer: the first time the game starts from MOG you are asked, once, and **Options > Browser game...** asks again, or turns it
  off. A game MOG does not take for one (no such option) keeps opening your browser.
- **What changes**: the game starts with that option; when its server answers, MOG opens the page as an app window in
  `<game folder>/mog-browser`, and closes it, waiting for it to write its data, when the game ends (closing the launcher's window).
  The shortcuts (desktop entry, Steam) do the same through the client.
- **What is saved**: only `Default/Local Storage` and `Default/IndexedDB` of that profile (`game/mog-browser/...`), taken whole,
  including the database's `.log` files, which hold what was written last. Nothing else of the profile, the game's folder or its
  prefix counts, as for a game whose saves are listed (see Quiver Launcher below).
- **Restoring** puts the files back and removes the ones of those folders that the backup did not hold (copied into the restore's
  backup first): a database is a set of files that belong together. Do it with the game closed.
- **Your progress in your own browser is not moved**: the game starts empty in MOG's browser the first time.
- With no MOG client (a shortcut whose client was removed) the game starts without its browser; open its address by hand.

## Import external saves

A game installed by MOG that you also had outside MOG (itch.io, a Wine prefix of its own) can take your old progress in place of
the fresh saves it starts with: Options > Saves... > **Import external saves...**.

- It works once the game has saved from here at least once: that is how MOG learns which folders the game writes its saves to.
  Before that the button only says so (start the game, save, close it, come back).
- In every list of prefixes, a Steam game's folder (`.../compatdata/3240220`) has the game's name after it
  (`.../compatdata/3240220 (Grand Theft Auto V Enhanced)`), read from the `appmanifest` Steam keeps beside it, or from the
  non-Steam shortcut with that id; a folder of a game Steam no longer has on this disk is shown as it is.
- You say where the old saves are: **another Wine prefix** (the list of prefixes MOG knows, with Default ones marked, or any
  folder) for the saves the game keeps in its prefix, or **the old game folder** for those it keeps next to itself. A game that
  uses both is done in two steps. A native game that keeps its saves below `~/.config` or `~/.local/share` has nothing to
  import: an older install wrote to the same places.
- MOG looks in the other place for the same folders (never a whole Documents folder: the game's own subfolder, or the one file)
  and lists what is not the same as here. If some of those files are older than the ones the game has now, you choose between
  all of them and only the new and newer ones.
- What is put in replaces the fresh files, which are first copied to a backup archive (the same one a restore makes), and the result
  is backed up to the server as a new version. A game added with **Add local game** does not have the button: its saves are the
  old ones already.

## Define saves: what to back up, by hand

Some games, ports above all, write shader and build caches beside their saves, and those are taken for saves and bloat the
server. **Options > Saves... > Define saves...** teaches MOG what to back up. The rules live on the server, per game, so
every machine follows them and the web UI's **Files > Saves** tab edits the same list.

- **Blacklist** a file or a folder (everything in it): it is never backed up, and a restore leaves it in the archive. It is
  listed greyed with a red *blacklisted* tag. Taking the rule off (Enter on it, or the tag's x on the web) backs the path up
  again the next time it is there.
- A rule can also be a **pattern**, typed with **Add a pattern...**: `*.png` is every png wherever it is (capitals do not count),
  `cache*` a folder of that name and all that is in it, `game/*/shaders` a folder at any name, `game/**.bin` crosses folders,
  `[0-9]` is one character of a class. `re:` and a regular expression (`re:\.(png|jpg)$`) is searched in the whole path and
  is case sensitive unless it says `(?i)`. MOG checks it before sending it and says why when it does not work. A pattern
  on the *added* list only keeps files the scan already found: there is nowhere to look for it.
- **Add** a file or a folder by hand: it is backed up even where the scan would not look, or would not have taken it
  (a folder added this way is taken whole, without the cache and log rules). It is listed with a green *added* tag, taken off
  the same way. The **added** list is stronger than the blacklist, whichever rule is more specific: blacklist `game/thisgame` and add `game/thisgame/saves`, and everything in the game is left out except its saves (a pattern added keeps what it names the same way, so `*.sav` added keeps the saves a blacklisted folder holds).
- **Add a file or folder...** picks it on this disk; MOG names it the way an archive does (`game/...` inside the game's folder,
  `users/USER/...` in the profile of its Wine prefix, `xdg-config/...` below the home folder) and asks which list.
- **Saved files...** lists the files of one version kept on the server. **Edit** ticks files to **Delete from the server**
  (they are taken out of that version's archive; the files on this machine stay), **Blacklist** or **Un-blacklist**. Delete and
  blacklist are separate: blacklisting stops new uploads, deleting frees what is stored. The server lists up to a thousand
  files of a version.
- A rule never touches versions already stored, and a backup uses the rules it read last when the server cannot be asked
  (an older server has none: nothing changes). The server also drops blacklisted files from an upload it gets, so a machine
  that has not read the rules yet cannot put them back.
- When MOG asks which folders are a game's saves, it shows where each one is on this disk (inside the prefix, the game's folder or
  the Flatpak app's), not the name its archive gives it.

## Mods, patches and DLC are not saves

Files a mod, a patch or a DLC adds are written into the game's install manifest when MOG installs or applies them (the same
record an install makes), so save sync tells them from what the game writes and never backs them up as saves. Mods you copy
in by hand are in no manifest; they are told apart by where they are, as above.

- To tell the installer's files from the game's, a file is read once and compared with the manifest. Its size, time and
  checksum are then kept (`manifests/<game id>.verified.json`), and a backup only reads a file again when its size or time
  changed. An install fills this list as it finishes, so even the first backup does not read the whole game: that took
  minutes for a big game on a Steam Deck's SD card.

## Command line

`mog --save-sync GAME_ID` backs a game up (add `--window` to show the small "Syncing saves" window). `--save-pre` and
`--save-watch` are what the shortcut runs.

## Logs

What the save steps do is written to `logs/client.log` in the client's data folder (and to the Logs tab for a game started
from MOG):

- the game's processes when they are seen, a line every five minutes while it keeps running (with the processes that count
  as the game, so one that never ends is visible), and when it ended;
- each backup's start, the scan, the upload and the result, with how long it took.

Settings > General > "Send the log with saves" (off by default) also sends this device's log (the client log and the game's
launch log, the newest part) to the server whenever a backup uploads something or goes wrong, at most every 30 seconds. A game that never ran has no
saves to back up, so its log is sent apart, whenever the launch settings could not be taken at the start or the game ends within two
minutes of starting (or never showed up), with winetricks' and winecfg's output (`tool-<id>.log`) added. The
server keeps the newest one per device under Profile > My devices > Log.

To see why a game dies with no message, have Proton write its own debug log: start the client with `MOG_PROTON_LOG=1`, or create an
empty file `proton-log` in the client's data folder. Each game started with the client's own Play button then runs with `PROTON_LOG=1`
(not one started from its launch script, desktop entry or Steam shortcut, whose command is already written), and the end of the newest `steam-*.log` there is sent with the rest. Off by default: the log is large and slows the game.

## The library marks

A game whose files are gone from the server but whose saves are kept has an amber corner and a floppy disk; a game added from
outside MOG that the server never had files for has the same floppy on a green corner. One that has only
mods or DLC and nothing that installs it has a violet corner and a puzzle piece.
