# Kad

A music player that lives in your terminal. Keyboard-driven, fast, and built around your own music library, with lyrics that follow along as the song plays and the ability to keep several devices in sync.

## What you can do with it

- **Organise your music your way.** Build playlists, nest playlists inside playlists, and move songs around with a simple clipboard.
- **Shuffle you can trust.** Shuffle never repeats a song until the whole playlist has played, and you can go back to the previous track and get the same song you just heard. Pick a shuffle number to replay the exact same order later.
- **Lyrics that follow the music.** The current line is highlighted as the song plays. Jump to any line to skip to that part of the song.
- **Chords to play along.** Lyrics can include chord lines. Transpose them up or down, or switch to solfeo names (DO, RE, MI...).
- **Find and fix lyrics.** Search for lyrics online, edit them in your text editor, or time them yourself by tapping Enter as each line is sung.
- **Keep your devices in sync.** Connect two libraries (for example your laptop and your desktop) and choose which changes to bring across: new songs, renames, lyrics and playlist changes.
- **Add songs from the web.** Paste a link and the audio is downloaded straight into your library.
- **Listening history.** Finished tracks are logged to a History playlist, and a statistics view shows how your library has grown over time.

## Getting started

### What you need

- A Linux system and a terminal emulator
- Python 3.8 or newer
- [VLC](https://www.videolan.org/) installed on your computer
- A few Python packages: `python-vlc` and `aiohttp`
- Optional: `yt-dlp` (to download songs from links) and `gedit` (to edit lyrics from inside the player)

### Install

```bash
git clone https://github.com/ausernamemore/kad
cd kad
pip install python-vlc aiohttp
```

### Run

```bash
python main.py [path to your music library folder; pass an empty directory to create one]
```

The player opens on your **Home** playlist. Use `w` and `s` to move up and down, then play something (see below).

## A quick tour

Kad is controlled entirely from the keyboard, in the spirit of Vim. There are two ideas to learn:

1. **Direct keys** do the everyday things: play, pause, skip, change volume.
2. **The `.` menu** holds everything else. Press `.` and a menu of options for the current screen appears. Press the letter shown for the action you want. If you get lost, you can always back out and look again.

### Everyday keys

| Key | What it does |
|---|---|
| `q` | Close the selected tab |
| `w` / `s` | Move up / down |
| `d` | Open the selected playlist |
| `a` | Go back to the previous playlist |
| `Space` | Play / pause |
| `j` / `k` | Previous / next song |
| `←` / `→` | Rewind / fast-forward 5 seconds |
| `+` / `-` | Volume up / down |
| `v` | Type an exact volume (0-100) |
| `m` | Set a shuffle number (`0` turns shuffle off) |
| `W` | Open a new tab (more on this below) |
| `.` | Open the action menu |

The bar at the bottom of the screen shows what's playing, whether you're in sequential (`[seq]`) or shuffle (`[RND]`) mode, and how much time is left.

### Playing music

1. Move to a song with `w` / `s`.
2. Press `.` then `p` and `p` again to play in order, or `.` `p` `r` to play shuffled.
3. When a song ends, the next one starts automatically. Playback wraps around once all songs have been played.

Playlists play from the playlist you started in, so start from the playlist you want to listen to.

### Tabs

Press `W` to open a new tab:

| Key | Opens |
|---|---|
| `h` | Your Home playlist |
| `p` | The playlist that's playing now |
| `l` | The lyrics screen |
| `i` | A view of everything in your library |
| `m` | Sync with another library on this computer |
| `n` | Start sharing your library over the network |

The first tab, the **Debugger**, is a log of everything the player is doing. It is useful when something goes wrong. Pressing `q` there closes the player.

## Everyday tasks

### Find things

Press `.` then `f` and type part of a song's name. Separate several words with spaces to search for all of them. Prefix a word with `!` to exclude it. You can also search for songs with missing audio (`\err`) or songs that already have lyrics (`\lrc`). `.` `d` jumps to a specific date, and `.` `i` jumps to a position number (use `i` `0` to jump back to the top of the playlist).

For advanced users, it is also possible to search by uuid (`\uuid`) or by author (`\auth`). Authorship distinguishes different devices on a common playlist. These are always shown next to the titles, on the right of the display.

### Add songs and playlists

In a playlist, press `.` then `+`, then `s` for a new song or `l` for a new playlist. New entries start empty. Give them a name with `.` `e` `n`, then attach audio:

- From a file on your computer: `.` `e` `c`, then type the file path.
- From the web: `.` `e` `y`, then paste the link.

### Move songs between playlists

1. Press `.` `Space` on each song you want to copy. Copied songs are highlighted.
2. Open the destination playlist and press `.` `s` `v` to paste them there.

You can type `.` `s`: `x` to clear the clipboard

### Modify playlists

Press `x` to start a range selection, then scroll down to extend the range as needed.
- Press `.` `-` and confirm to remove the marked range from the playlist.
- Or press `.` `s` `a` to add everything in the range to the clipboard.
- If you want to cancel the range, simply scroll upwards past the start of it.

You can also extend ranges by searching (`.` `f`) or by jumping to an index (`.` `i`), always below the start of the range.

### Use lyrics

Open the lyrics tab with `W` then `l` while a song is playing.

- If the song has timed lyrics, the current line follows the music. Scroll with `w` / `s`, and press `d` to jump the song to the selected line.
- No lyrics yet? Press `.` then `b` to search online, pick a result and confirm.
- Want to edit or write them yourself? Press `.` `e` to open them in your text editor.
- **Transpose chords:** `.` `+` and `.` `-` shift the key. `.` `k` switches between letter chords and solfeo.
- **Time the lyrics yourself:** play the song, press `.` `s`, then press Enter as each line begins. Annotations like verse and chorus labels are carried through automatically. After the last line, press Enter once more and confirm to save. Nothing is saved until you confirm, and starting over simply cancels the old attempt.

Lyrics are ordinary `.lrc`-style lines:

```
[01:23.40] Some lyric line here
```

To add a chord or section label above a line, put an annotation line before it. The label sits in an 8-character field, padded with spaces:

```
<chorus  >  C          G
[01:23.40] Some lyric line here
```

The available labels are `verse`, `chorus`, `bridge`, `other` and `text`, each shown in a different colour. You can use `text` annotations for non-musical purposes too.

### Keep libraries in sync

1. On one device, press `W` then `n` and confirm to start sharing.
2. On the other, connect to it. A sync tab opens listing every difference found, colour-coded by type (names, songs, lyrics, playlists).
3. Use `.` `Space` to approve the changes you want, or `.` `a` to approve everything. `.` `f` filters the list by type.
4. Press `.` `c` and confirm to apply the approved changes.

If you'd rather ignore the differences for good, `.` `x` marks them all as "leave as is". To sync with another library on the same computer, use `W` then `m` and type its folder path.

## A word of caution

- **Only share on networks you trust.** Sharing your library has no password or encryption, so anyone on the same network who runs Kad could connect.
- **Sync libraries you trust.** A damaged library can damage yours when merged, so keep backups.
- Removing a song's contents from the library (`.` `e` `x`) cannot be undone.
