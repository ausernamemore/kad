from elements import *
import sys
import re
import socket
import subprocess

# TODO:
    # Deprecate porcentual container (Container) widget
    # Mitigate atomicity constraint -> make upper bits of btype random as to avoid collisions
        # Or add 1 more byte and make that one random, leaving the other one for element type

EMPTY = Text("")

class Playback:
    STYLE = {
        "Box": (Color.WHITE, Color.BLACK),
        "List": (Color.WHITE, Color.BLACK),
        "Text": (Color.WHITE, Color.BLACK),
        "Song:Playing": (Color.GREEN, Color.BLACK),
        "Song:Paused": (Color.YELLOW, Color.BLACK),
    }

    class Shuffle:  # Random playback helper functions
        @staticmethod
        def Benchmark(k, limit=1):  # tests the expressive power of the parameters for a given bit length. WARNING: VERY SLOW
            import math
            distinct = set()
            n = 1 << k
            def testSeed(seed):
                permutation = ""
                md5 = hashlib.md5()
                for i in range(n):
                    md5.update(Playback.Shuffle.Forward(seed, k, i).to_bytes(math.ceil(k/8), 'little', signed=False))
                distinct.add(md5.digest())

            expected = math.factorial(n)  # number of possible bijections
            seed = 0
            for seed in range(limit*expected):
                testSeed(seed)
                if len(distinct) >= expected: break
            achieved = len(distinct)
            return f"Achieved {achieved}/{expected} permutations of {k} bits ({int(100*achieved/expected)}%); tried up to seed {seed}"

        ROUNDS = 3
        @staticmethod
        def Noise(seed, r, x):  # returns a single bit of noise
            x &= 0xFFFFFFFF
            x ^= (seed + 0x9E3779B9 * (r + 1)) & 0xFFFFFFFF
            x = ((x ^ (x >> 16)) * 0x7FEB352D) & 0xFFFFFFFF
            x ^= x >> 15
            x = (x * 0x846CA68B) & 0xFFFFFFFF
            x ^= x >> 16
            x = (x * 0x85EBCA6B) & 0xFFFFFFFF
            x ^= x >> 13
            x = (x * 0xC2B2AE35) & 0xFFFFFFFF
            x ^= x >> 16
            return x & 1
        @staticmethod
        def Forward(seed, k, value):
            if k == 0: raise Exception("k must be at least 1!")
            for r in range(k*Playback.Shuffle.ROUNDS):
                x = value >> 1
                lsb = value & 0b1
                value = ((lsb ^ Playback.Shuffle.Noise(seed, r, x)) << (k-1)) + x
            return value
        @staticmethod
        def Reverse(seed, k, value):
            if k == 0: raise Exception("k must be at least 1!")
            maskLower = (1 << (k-1)) - 1
            for r in reversed(range(k*Playback.Shuffle.ROUNDS)):
                x = value & maskLower
                msb = value >> (k-1)
                value = (x << 1) + (msb ^ Playback.Shuffle.Noise(seed, r, x))
            return value

    def __init__(self, main, volume=70):
        self.wrapper = Wrapper(EMPTY)
        self.widget = self.wrapper.withStyle(Playback.STYLE)
        self.randomseed = None
        self.volume = volume
        self.player = None
        self.metadata = None
        self.main = main

    async def start(self):
        import vlc
        self.vlc = vlc
        self.instance = self.vlc.Instance("--quiet --no-xlib")
        self.player = self.instance.media_player_new()

        self.timeElapsed = Text("---")
        self.timeTotal = Text("---", align='right')
        self.progress = ProgressBar(sid="Song:Paused")
        self.box = Box(self.progress
            .addFixedLeft(14, self.timeElapsed)
            .addFixedRight(14, self.timeTotal))

    def stop(self):
        if self.metadata:
            self.player.stop()
            self.wrapper.swap(EMPTY)
            self.metadata = None

    def setVolume(self, log, fix=None, add=None):
        if fix is not None:
            self.volume = fix
        if add is not None:
            self.volume += add
        self.volume = max(0, min(100, self.volume))
        log(f"(playback->volume) set volume to {self.volume}%")
        if self.player is not None:
            self.player.audio_set_mute(False)
            self.player.audio_set_volume(self.volume)

    def beat(self):
        if not self.metadata: return
        if self.metadata.length is None:
            # wait 1 second before fetching length (weird stuff happens otherwise)
            if self.player.get_state() == self.vlc.State.Playing and time.time() > self.metadata.elapsed + 1:
                self.metadata.length = self.player.get_length() 

        elapsed = self.player.get_time()
        portion = self.player.get_position()
        self.timeElapsed.text = "[" + ("seq" if self.randomseed is None else "RND") + "] " + reprMilis(elapsed)
        self.timeElapsed.draw()
        if 0 <= portion <= 1:
            self.progress.prog = portion
            self.progress.draw()

        self.timeTotal.text = ('---' if self.metadata.length is None else
            reprMilis(self.metadata.length - elapsed) + ' / ' + reprMilis(self.metadata.length))
        self.timeTotal.draw()

        if self.player.get_state() == self.vlc.State.Playing:
            for i in self.main.pager.pages:
                if isinstance(i.page, Lyrics):
                    i.page.lrcstep(elapsed)

        if self.player.get_state() == self.vlc.State.Ended:  # music finished
            self.skip(history=True)

    def skip(self, backwards=False, history=False):
        if not (meta := self.metadata): return
        self.stop()
        log = self.main.broadcast(f"(playback->skip) fetching next element to play")
        self.main.runAsync(self.skipAsync(log, meta, backwards, history), context=log)
    async def skipAsync(self, log, meta, backwards, history):
        if history:  # add just-played song to history playlist
            logHistory = log(f"adding finished track to history")
            homeuuid = await GetHome(logHistory, self.main.mainlib)
            pe = await self.main.mainlib.processor.getPeAsync(logHistory, homeuuid, 1)  # fetch History as Home's 1st element
            if pe is None or not isinstance(pe.lib.kind, EList):
                logHistory(f"No history playlist available!", error=True)
            else:
                await self.main.mainlib.processor.addToPlaylist(logHistory, pe.lib, meta.song.uuid)

        listuuid, index = meta.playdata
        size = await self.main.mainlib.processor.getCountAsync(log, listuuid)
        for i in range(size):  # try to fetch next candidate
            if size == 1:  # just one element -> play that element
                index_next = 1
            elif self.randomseed is None:
                zerobased = index-1
                index_next = ((zerobased-1 if backwards else zerobased+1) % size)+1
            else:
                k = (size-1).bit_length()
                mask = (1 << k) - 1
                counter = Playback.Shuffle.Reverse(self.randomseed, k, index-1)
                index_next = size+1  # dummy value to enter loop
                while index_next > size:  # try until index_next is within playlist (not a blank)
                    counter = (counter-1 if backwards else counter+1) & mask
                    index_next = Playback.Shuffle.Forward(self.randomseed, k, counter)+1
                    log(f"trying candidate {counter}/{mask+1} (i{index_next}) for random seed {self.randomseed}")
            if await self.playAsync(log, listuuid, index_next): break  # element played -> we're done!
            index = index_next  # otherwise, pretend it was played and fetch next candidate
        else:
            log(f"no available element found!", error=True)

    async def playAsync(self, log, listuuid, index):
        log = log(f"(playback->play) playing from playlist {listuuid.hex()} -> i{index}")
        pe = await self.main.mainlib.processor.getPeAsync(log, listuuid, index)
        if pe is None: return
        if self.player is None: await self.start()
        song = pe.lib
        if not isinstance(song.kind, ESong):
            log(f"skipped '{song.name}'; not a song", error=True)
            return
        if not (await self.main.mainlib.fileExists(song.kind.fsong)):
            log(f"skipped '{song.name}'; no audio source available", error=True)
            return  # song does not exist -> fail

        # stop current if already playing
        self.stop()
        # play a song
        self.metadata = SimpleNamespace(song=song, playdata=(listuuid, pe.index))
        media = self.instance.media_new(self.main.mainlib.realpath(song.kind.fsong))
        self.metadata.length = None
        self.player.set_media(media)
        self.setVolume(log)
        self.player.play()
        self.metadata.elapsed = time.time()
        self.progress.sid = "Song:Playing"
        self.progress.draw()
        self.box.title = song.name
        self.box.draw()
        self.wrapper.swap(self.box)
        self.main.refreshSync(log, Lyrics)
        return True  # success!

    def playpause(self):
        if not self.metadata: return
        self.progress.sid = "Song:Playing" if self.player.get_state() == self.vlc.State.Paused else "Song:Paused"
        self.progress.draw()
        self.player.pause()

    def jump(self, milis):
        if milis == 0: return  # nothing to jump
        if not self.metadata: return
        if not self.metadata.length: return
        self.seekToMilis(self.player.get_time() + milis)

    def seekToMilis(self, milis):
        if not self.metadata: return
        if not self.metadata.length: return
        if not self.player.is_seekable(): return
        milis = max(0, min(self.metadata.length, milis))
        self.player.set_position(milis / self.metadata.length)

def ParsePeriod(reason, then):
    def helper(period_str):
        try:
            UNITS = "wdhms"
            SECONDS_PER_UNIT = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
            text = period_str.strip()
            if not text:
                raise ValueError("Empty duration string")
            # Whole string must be a sequence of <number><unit> tokens
            if not re.fullmatch(r"(?:\d+[wdhms])+", text):
                raise ValueError(f"Invalid duration format: {text!r}")
            result = 0
            last_index = -1
            for number, unit in re.findall(r"(\d+)([wdhms])", text):
                value = int(number)
                if value <= 0:
                    raise ValueError(f"Value for '{unit}' must be positive and non-zero")
                index = UNITS.index(unit)
                if index <= last_index:
                    raise ValueError(
                        f"Unit '{unit}' is duplicated or out of order (expected w, d, h, m, s)"
                    )
                last_index = index
                result += SECONDS_PER_UNIT[unit] * value
        except ValueError:
            return VimLike.Parser.Error(["err: invalid period (must be in descending order, w=weeks, d=days, h=hours, m=minutes, s=seconds, such as 1w2h30s)"])
        else:
            return then(result)
    return VimLike.Parser.String(reason, helper)
def ParseDate(reason, then):
    def helper(date_str):
        try:
            ts = int(datetime.strptime(date_str, DATEFORMAT).timestamp())
        except ValueError:
            try:
                ts = int(datetime.strptime(date_str, DATEFORMATALT).timestamp())
            except ValueError:
                return VimLike.Parser.Error(["err: invalid date"])
        return then(ts)
    return VimLike.Parser.String(reason, helper)

class Page:
    async def refreshAsync(self, log): pass
    def onQuit(self): pass

class MergeWindow(Page):
    MAXWORKERS = 64
    WORKING = Text("Working...", sid="MW:Loading")
    STYLES = {
        "MW:Text": (Color.WHITE, Color.BLACK),
        "MW:Loading": (Color.YELLOW, Color.BLACK)
    }
    STYLE_SUGGESTED = {
        "MW:Error": (Color.RED, Color.BLACK),
        "name update": (Color.YELLOW, Color.BLACK),
        "song update": (Color.GREEN, Color.BLACK),
        "lrc update": (Color.BLUE, Color.BLACK),
        "playlist merge": (Color.MAGENTA, Color.BLACK)
    }
    STYLE_FOCUSED = {
        "MW:Error": (Color.RED, Color.WHITE),
        "name update": (Color.BLACK, Color.WHITE),
        "song update": (Color.BLACK, Color.WHITE),
        "lrc update": (Color.BLACK, Color.WHITE),
        "playlist merge": (Color.BLACK, Color.WHITE)
    }
    STYLE_APPROVED = {
        "name update": (Color.WHITE, Color.BLACK),
        "song update": (Color.WHITE, Color.BLACK),
        "lrc update": (Color.WHITE, Color.BLACK),
        "playlist merge": (Color.WHITE, Color.BLACK)
    }

    def onQuit(self):
        self.main.runAsync(self.lib2.terminate())  # close external library

    def __init__(self, main, remote):
        self.main = main
        self.lib1 = self.main.mainlib
        self.lib2 = remote
        self.STANDBY = Text(f"Connected to library {remote.displayName}! No actions suggested.", sid="MW:Loading")
        self.wrapper = Wrapper(self.STANDBY)
        self.widget = self.wrapper.withStyle(MergeWindow.STYLES)
        self.widget.page = self

        self.scroll = List(self.fetch, 0, sid="MW:Text")
        self.pageparser = VimLike.Parser.Choice({
            " ": ("toggle selected action", self.toggleSelected),
            "a": ("toggle all", self.toggleAll),
            "f": ("filter by", VimLike.Parser.Choice({
                "n": ("name updates", lambda: self.filterOut(lambda row: row.reason == "name update")),
                "l": ("lrc updates", lambda: self.filterOut(lambda row: row.reason == "lrc update")),
                "s": ("song updates", lambda: self.filterOut(lambda row: row.reason == "song update")),
                "p": ("playlist merges", lambda: self.filterOut(lambda row: row.reason == "playlist merge"))
            })),
            "c": ("run discovery, performing approved actions", lambda:
                VimLike.Parser.Confirm(f"{len(self.mergevectors)} merging actions will be performed! confirm?", then=lambda:
                    self.main.runAsync(self.performAsync()))),
            "x": ("run discovery, excluding found differences",
                VimLike.Parser.Confirm("are you sure? all discovered mismatches will be ignored until further changes!", then=lambda:
                    self.main.runAsync(self.excludeAsync()))),
            "i": ("inspect this library", lambda:
                self.main.runAsync(self.main.newWindow(LibraryPlaylist(self.main, self.lib2))
                    .refreshAsync(self.main.broadcast(f"inspecting {self.lib2.displayName}..."))))
        })
        self.mergevectors = set()  # contains all approved actions by user

    async def mergeVersion(self, getlog, uuid, tracked):
        # Update clog
        if tracked.notUPD:  # elements not up-to-date -> if modified, update independently
            if tracked.modified1: await self.lib1.clog.bump(getlog(), uuid)
            if tracked.modified2: await self.lib2.clog.bump(getlog(), uuid)
        else:  # no further actions needed -> elements are up-to-date or an exclusion was set
            if tracked.modified1 and tracked.modified2:  # cross-update -> fresh common token for both
                common = Clog.randomToken()
                await self.lib1.clog.bump(getlog(), uuid, token=common)
                await self.lib2.clog.bump(getlog(), uuid, token=common)
            elif tracked.modified1:
                token2 = await self.lib2.clog.getToken(await self.lib2.clog.getPos(uuid))
                await self.lib1.clog.bump(getlog(), uuid, token=token2)  # only lib1 modified
            elif tracked.modified2:
                token1 = await self.lib1.clog.getToken(await self.lib1.clog.getPos(uuid))
                await self.lib2.clog.bump(getlog(), uuid, token=token1)  # only lib2 modified
            else:  # neither modified -> correct clogs so they don't differ
                # deterministically choose one token as authoritative and invalidate the other one
                # (this might push the false positive to other devices but will still guarantee eventual consistency)
                token1 = await self.lib1.clog.getToken(await self.lib1.clog.getPos(uuid))
                token2 = await self.lib2.clog.getToken(await self.lib2.clog.getPos(uuid))
                tokenUnion = max(token1, token2)  # (to guarantee eventual consistency, tokenUnion must converge across multiple merges)
                if token1 != tokenUnion:
                    logCorrected = getlog()(f"corrected clog entries for up-to-date/excluded element {uuid.hex()}")
                    await self.lib1.clog.bump(logCorrected, uuid, token=tokenUnion)
                if token2 != tokenUnion:
                    logCorrected = getlog()(f"corrected clog entries for up-to-date/excluded element {uuid.hex()}")
                    await self.lib2.clog.bump(logCorrected, uuid, token=tokenUnion)

    async def discovery(self):
        self.difflist = []
        self.wrapper.swap(MergeWindow.WORKING)
        if Playlist.clipboard:
            log = self.main.broadcast(f"(sync->discovery) collecting selected elements...")
            candidates = Playlist.clipboard
        else:
            log = self.main.broadcast(f"(sync->discovery) collecting differing elements...")
            candidates = await Clog.fastdiff(log, self.lib1, self.lib2)
        return log, candidates

    async def excludeAsync(self):
        log, candidates = await self.discovery()
        logCmp = log(f"correcting versions...")
        logCnt = log(f"discovering... ({len(candidates)} candidates)", limit=1)
        exclusion = SimpleNamespace(notUPD=False, modified1=False, modified2=False)
        async with self.lib1.clog.batch(log), self.lib2.clog.batch(log):
            for cnt, uuid in enumerate(candidates, 1):
                await self.mergeVersion(lambda: logCmp, uuid, exclusion)
                logCnt(f">> [{('#'*round(60*cnt/len(candidates))).ljust(60)}]")

        self.mergevectors = set()
        self.wrapper.swap(self.STANDBY)

    async def mergeItem(self, log, uuid):
        kind = Element.Deconstruct(uuid)
        tracked = SimpleNamespace(
            modified1=False,  # track whether lib1's copy was modified
            modified2=False,  # track whether lib2's copy was modified
            notUPD=False,  # track whether copies are now up-to-date
            latestName=None,
            logItem=None)

        def getlog():
            if not tracked.logItem:
                tracked.logItem = log(f"merging {uuid.hex()} -> {tracked.latestName}")
            return tracked.logItem

        def isApproved(direction, reason, d1=None, d2=None):
            assert (tracked.latestName is not None)
            identifier = f"{uuid.hex()}:{reason} ({direction})"
            if identifier in self.mergevectors: return True  # -> action already approved
            tracked.notUPD = True  # an action was suggested -> elements not up to date
            if direction == "!":  # -> action cannot be performed
                identifier = None
                sid = "MW:Error"
            else:
                sid = reason
            w = (Container(False)
                .add(.3, Text(
                    "("
                    + (f"{d1} {direction} {d2}" if type(d1)==type(d2)==int else direction)
                    + f") {reason}",
                    sid=sid))
                .add(.7, Text(f"({uuid.hex()}) {tracked.latestName}", sid=sid))
                .ready())
            self.difflist.append(SimpleNamespace(
                reason = reason,
                identifier = identifier,
                wapproved = w.withStyle(MergeWindow.STYLE_APPROVED),
                wsuggested = w.withStyle(MergeWindow.STYLE_SUGGESTED),
                wfocused = w.withStyle(MergeWindow.STYLE_FOCUSED)))

        # Name synchronisation
        ndate1, name1 = await self.lib1.fetchName(kind)
        ndate2, name2 = await self.lib2.fetchName(kind)
        ndate1i, ndate2i = BtI(ndate1), BtI(ndate2)
        if ndate1i > ndate2i:
            tracked.latestName = name1
            if isApproved("-->", "name update", d1 = ndate1i, d2 = ndate2i):
                await self.lib2.copyFrom(getlog(), self.lib1, kind.fname)
                tracked.modified2 = True
        elif ndate1i < ndate2i:
            tracked.latestName = name2
            if isApproved("<--", "name update", d1 = ndate1i, d2 = ndate2i):
                await self.lib1.copyFrom(getlog(), self.lib2, kind.fname)
                tracked.modified1 = True
        else:
            tracked.latestName = name1  # we could use name2 as well since it's the same

        # Element-specific synchronisation
        try:
            await kind.synchronise(getlog, isApproved, tracked, self.lib1, self.lib2)        
        except Exception as e:
            isApproved("!", str(e))
            #getlog()(traceback.format_exc(), error=True)

        await self.mergeVersion(getlog, uuid, tracked)

    async def performAsync(self):
        log, candidates = await self.discovery()
        logCmp = log(f"merging elements ({MergeWindow.MAXWORKERS} at a time)...")
        logCnt = log(f"discovering... ({len(candidates)} candidates)", limit=1)
        async with self.lib1.clog.batch(log), self.lib2.clog.batch(log):
            sem = asyncio.Semaphore(MergeWindow.MAXWORKERS)
            cnt = 0
            def completed():
                nonlocal cnt
                cnt += 1
                sem.release()
                logCnt(f">> [{('#'*round(60*cnt/len(candidates))).ljust(60)}]")
            start = time.time()
            for uuid in candidates:
                await sem.acquire()
                self.main.runAsync(self.mergeItem(logCmp, uuid), callback=completed, context=log)
            # once all items have been processed, wait for all workers to finish
            for _ in range(MergeWindow.MAXWORKERS): await sem.acquire()
            elapsed = round(time.time() - start, 2)
            log(f"{len(self.difflist)} actions suggested in {elapsed} seconds!")

        self.mergevectors = set()
        if len(self.difflist) == 0:
            self.wrapper.swap(self.STANDBY)
        else:
            self.scroll.size = len(self.difflist)
            self.scroll.scrollSet()
            self.wrapper.swap(self.scroll)

    def toggleAll(self):
        for row in self.difflist:
            if row.identifier is None: continue
            try:
                self.mergevectors.remove(row.identifier)
            except KeyError:
                self.mergevectors.add(row.identifier)
    def filterOut(self, condition):
        self.wrapper.swap(MergeWindow.WORKING)
        self.difflist = [row for row in self.difflist if condition(row)]
        self.scroll.size = len(self.difflist)
        self.scroll.scrollSet()
        self.wrapper.swap(self.scroll)
    def toggleSelected(self):
        if not self.scroll.onScroll(): return VimLike.Parser.Error(["err: no action selected"])
        row = self.difflist[self.scroll.pos]
        if row.identifier is None: return VimLike.Parser.Error(["err: the selected action cannot be performed"])
        try:
            self.mergevectors.remove(row.identifier)
        except KeyError:
            self.mergevectors.add(row.identifier)
        self.scroll.scrollDown()

    def fetch(self, index):
        row = self.difflist[index]
        return (
            row.wfocused if self.scroll.pos == index else
            row.wapproved if row.identifier in self.mergevectors else
            row.wsuggested)

    def onkey(self, key):
        if key == '.':
            return self.pageparser
        elif key == 'w':
            if self.scroll: self.scroll.scrollUp()
        elif key == 's':
            if self.scroll: self.scroll.scrollDown()

class Networking:
    Server = None

    @staticmethod
    async def GoOnlineAsync(main, port=5000):
        if Networking.Server is not None:
            main.broadcast(f"(network) a server is already running", error=True)
            return
        async def handle_client(reader, writer):
            await Networking.HandleClient(main, reader, writer)
        Networking.Server = await asyncio.start_server(handle_client, "0.0.0.0", port)

    @staticmethod
    async def HandleClient(main, reader, writer):
        try:
            addr = writer.get_extra_info("peername")
            sock = writer.get_extra_info("socket")
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            hs = await reader.readexactly(len(LibObjRemote.Handshake))
            if hs == LibObjRemote.Handshake:
                name = f"{addr[0]}:{addr[1]}@"
                def bd(msg, error=False): return main.broadcast(f"{name} -> " + msg, error=error)
                remote = KadProcessor(main).onto(LibObjRemote(reader, writer, bd=bd))
                remote.displayName = name

                main.newWindow(MergeWindow(main, remote))  # TODO: put this newWindow outside async function!
                await remote.listen()  # note: hangs until connection is lost or error occurs

            else:
                if LibObjRemote.Generic in hs:
                    main.broadcast("(network) a Kad client attempted to connect but its version did not match. Check versions!")
                else:
                    main.broadcast("(network) a device attempted to connect but could not be identified as a Kad client!")
                writer.close()
                await writer.wait_closed()
        except:
            pass
            #main.broadcast(traceback.format_exc(), error=True)

class Static(Page):
    STYLES_NORMAL = {
        "Text": (Color.WHITE, Color.BLACK),
    }
    STYLES_FOCUSED = {
        "Text": (Color.BLACK, Color.WHITE),
    }

    def __init__(self, main, getparser, title=""):
        self.main = main
        self.getparser = getparser
        self.scroll = List(self.fetch, 0)
        self.widget = Box(self.scroll, title=title)
        self.contents = []
        self.widget.page = self
    def setTitle(self, newtitle):
        self.widget.title = newtitle
        self.widget.draw()
    def fetch(self, index):
        w = self.contents[index]
        return w.wfocused if index == self.scroll.pos else w.wnormal
    def addEntry(self, entry):
        self.contents.append(SimpleNamespace(
            entry = entry,
            wfocused = entry.withStyle(Static.STYLES_FOCUSED),
            wnormal = entry.withStyle(Static.STYLES_NORMAL)))
        self.scroll.size = len(self.contents)
        self.scroll.scrollSet()
    def onkey(self, key):
        if key == '.':
            return self.getparser(self.contents[self.scroll.pos].entry if self.scroll.onScroll() else None)
        elif key == 'w': self.scroll.scrollUp()
        elif key == 's': self.scroll.scrollDown()

class Logbox(Page):
    STYLES_EXPANDED = {
        "Text": (Color.WHITE, Color.BLACK),
        "LB:Error": (Color.RED, Color.BLACK)
    }
    STYLES_FOCUSED = {
        "Text": (Color.BLACK, Color.WHITE),
        "LB:Error": (Color.RED, Color.WHITE),
    }
    STYLES_COLLAPSED = {
        "Text": (Color.YELLOW, Color.BLACK),
        "LB:Error": (Color.YELLOW, Color.BLACK)
    }

    def __init__(self, main):
        self.main = main
        self.root = Logger(SimpleNamespace(ex=Logbox.STYLES_EXPANDED, co=Logbox.STYLES_COLLAPSED, hi=Logbox.STYLES_FOCUSED))
        self.scroll = self.root.deriveList("Text")
        self.broadcast = self.mkBroadcast(self.root)
        self.widget = Box(self.scroll, title = "Debugger (q to close player)", sid="Text").withStyle(Logbox.STYLES_EXPANDED)
        self.widget.page = self
        self.pageparser = VimLike.Parser.Choice({
            't': ("scroll to top", lambda: self.scroll.scrollSet()),
            'x': ("execute expression", VimLike.Parser.String("code", lambda s:
                VimLike.Parser.Confirm("are you sure? there are no safe guards here!", then=lambda: self.run(s)))),
            'd': ("dump subtree into file (in top-to-bottom order)", VimLike.Parser.String("save path", lambda s:
                self.dumpToFile(s, self.root.getAtIndex(self.scroll.pos))
                if self.scroll.onScroll() else VimLike.Parser.Error(["err: no subtree selected"])))
        })

    def collectLogs(self, logger):
        output = logger.row.text + "\n"
        for i in logger.children:
            output += self.collectLogs(i)
        return output
    def dumpToFile(self, path, logger):
        with open(path, "w") as sink: sink.write(self.collectLogs(logger))

    def mkBroadcast(self, logger):
        def chain(msg, error=False, limit=0):
            msg = datetime.fromtimestamp(int(time.time())).strftime('[%H:%M:%S] ') + msg
            return self.mkBroadcast(logger.log(msg, "LB:Error" if error else "Text", limit))
        return chain

    def run(self, exp):
        res = "<??>"
        try:
            res = str(eval(exp))
        except Exception as e:
            res = traceback.format_exc()
        finally:
            self.broadcast(res)

    def onQuit(self):
        for i in self.main.pager.pages:
            if i.page is self: continue
            i.page.onQuit()
        quit()  # if logger is closed, close whole program
    def onkey(self, key):
        if key == '.': return self.pageparser
        elif key == 'w': self.scroll.scrollUp()
        elif key == 's': self.scroll.scrollDown()
        elif key == 'd':
            if self.scroll.onScroll():
                self.root.getAtIndex(self.scroll.pos).toggleCollapsed()

class Lyrics(Page):
    MAXCOOLDOWN = 1  # time after navigation before lyrics snap back to synced position
    STYLE_UNREACHED = {"Text": (Color.BLUE, Color.BLACK)}
    STYLE_NORMAL = {"Text": (Color.WHITE, Color.BLACK)}
    STYLE_BRIDGE = {"Text": (Color.GREEN, Color.BLACK)}
    STYLE_CHORUS = {"Text": (Color.CYAN, Color.BLACK)}
    STYLE_VERSE = {"Text": (Color.YELLOW, Color.BLACK)}
    STYLE_OTHER = {"Text": (Color.RED, Color.BLACK)}

    Notes = ["A", "A#", "B", "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#"]
    NotesDict = {note: i for i, note in enumerate(
        ["A", "A#", "B", "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#"])}
    NotesSolfeo = ["LA", "LA#", "SI", "DO", "DO#", "RE", "RE#", "MI", "FA", "FA#", "SOL", "SOL#"]
    Pattern = re.compile(r'(A#|A|B|C#|C|D#|D|E|F#|F|G#|G)([^A-G#]*)')

    @staticmethod
    def processNote(key, solfeo, line):
        if solfeo or key > 0:
            def shift(match):
                note, suffix = match.groups()
                tone = (Lyrics.NotesDict[note] + key) % 12
                noteShown = (Lyrics.NotesSolfeo if solfeo else Lyrics.Notes)[tone]
                if solfeo:
                    if suffix[0:1] == "m":
                        noteShown = noteShown.lower()
                        suffix = " " + suffix[1:]
                return (noteShown + suffix).ljust(len(note + suffix))
            return Lyrics.Pattern.sub(shift, line)
        return line

    def beginsync(self):
        if not self.current.lrcs:
            return VimLike.Parser.Error(["err: no lrc available!"])
        if self.current.lib is None:
            return VimLike.Parser.Error(["err: no lrc active!"])
        if self.onSync:
            self.onSync.hook.fail(Exception("LRC sync aborted; no changes made!"))  # cancel current sync
        log = self.main.broadcast(f"(lrc->synctool) syncing lrc...")
        self.onSync = SimpleNamespace(hook = Hook(), index = 0, lib = self.current.lib, log = log)
        self.main.runAsync(self.writebufferAsync(self.onSync), context=log)
        self.scroll.scrollSet()
    async def writebufferAsync(self, persistent):
        await self.main.mainlib.updatestream(
            persistent.lib.kind.flrc,
            persistent.hook.reader,
            offset = 0, truncate=True)
        persistent.log("lyrics successfully updated")
        await self.refreshAsync(persistent.log)
    async def endsyncAsync(self):
        persistent, self.onSync = self.onSync, None
        if not persistent: return
        try:
            await persistent.lib.kind.songCreateAsync(self.main.mainlib, log=persistent.log, lrc=ctime())
        except Exception as e:  # exception will be re-raised (and reported) in writebufferAsync, so don't re-raise here
            persistent.hook.fail(e)
        else:
            persistent.hook.done()

    def onQuit(self):
        if self.onSync:
            self.onSync.hook.fail(Exception("LRC sync aborted; no changes made!"))

    def __init__(self, main):
        self.onSync = None
        self.main = main
        self.navcooldown = 0
        self.synced = -1
        self.current = SimpleNamespace(key=0, lib=None, solfeo=False, lrcs=[])
        self.scroll = List(self.fetch, 0)
        self.widget = Box(self.scroll, title="LRC")
        self.widget.page = self
        self.pageparser = VimLike.Parser.Choice({
            'r': ("reload lyrics", lambda: self.main.runAsync(self.refreshAsync(self.main.broadcast))),
            '+': ("change key up a semitone", lambda:
                self.main.runAsync(self.refreshAsync(self.main.broadcast, key=self.current.key+1))),
            '-': ("change key down a semitone", lambda:
                self.main.runAsync(self.refreshAsync(self.main.broadcast, key=self.current.key-1))),
            'b': ("search for lyrics online (provided by lrclib.net)",
                VimLike.Parser.String("search query", self.searchLRC)),
            'x': ("delete these lyrics",
                VimLike.Parser.Confirm("confirm removal (this cannot be undone!)", then=lambda:
                    self.main.runAsync(self.removeLRCAsync()))),
            'e': ("edit on text editor", lambda:
                self.main.runAsync(self.openOnEditor())),
            's': ("sync lyrics to song", self.beginsync),
            'k': ("toggle solfeo", lambda:
                self.main.runAsync(self.refreshAsync(self.main.broadcast, solfeo=not self.current.solfeo)))
        })
        self.main.runAsync(self.refreshAsync(self.main.broadcast))

    async def removeLRCAsync(self):
        if self.current.lib is None: return  # no song playing
        await self.main.mainlib.fileClear(self.current.lib.kind.flrc)

    def searchLRC(self, searchterm):
        log = self.main.broadcast("(searchLRC) fetching online lyrics...")
        new = self.main.newWindow(Static(self, title="Loading...", getparser=lambda entry:
            VimLike.Parser.Error(["err: no entry selected"]) if entry is None
            else VimLike.Parser.Confirm("apply this entry to playing element? (this will overwrite the current source!)", then=lambda:
                self.main.runAsync(self.applyLRC(entry), context=log))))
        self.main.runAsync(self.collectLRCAsync(log, new, searchterm))
    async def collectLRCAsync(self, log, new, searchterm):
        try:
            from urllib.parse import quote
            import aiohttp
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10, connect=5)) as session:
                query = f"https://lrclib.net/api/search?q={quote(searchterm)}"
                log(f"http session established, fetching {query}")
                async with session.get(query) as response:
                    log(f"response fetched, processing results")
                    json_data = await response.json()
                    results = []
                    for k in json_data:
                        if type(k) is not dict: continue
                        isSynced = "synced" if k['syncedLyrics'] else "RAW   "
                        duration = reprMilis(k['duration']*1000) if k['duration'] else "?"
                        entry = Text(f"{isSynced} {duration}, {k['artistName']} - {k['albumName']} - {k['trackName']}")
                        if k['syncedLyrics']:
                            entry.synced = True
                            entry.lrc = k['syncedLyrics']
                            new.addEntry(entry)
                        elif k['plainLyrics']:
                            entry.synced = False
                            entry.lrc = k['plainLyrics']
                            new.addEntry(entry)
                    new.setTitle(f"{len(new.contents)} results found")
        except Exception as e:
            new.setTitle(f"An error occurred fetching lyrics!")
            raise e
    async def applyLRC(self, entry):
        log = self.main.broadcast("(applyLRC) updating LRC source")
        if self.main.playback.metadata is None:
            log(f"no element playing; nothing to sync!", error=True)
            return
        lib = self.main.playback.metadata.song
        raw = entry.lrc if entry.synced else "".join(f"[00:00.00] {line}\n" for line in entry.lrc.splitlines())
        await self.main.mainlib.updateSync(lib.kind.flrc, io.BytesIO(raw.encode('utf-8')), offset = 0, truncate=True)
        await lib.kind.songCreateAsync(self.main.mainlib, log=log, lrc=ctime())
        self.main.refreshSync(log, Lyrics)

    def fetch(self, shown):  # return line, highlighted or not depending on sync and line timestamps
        line = self.current.lrcs[shown]
        return line.styled if self.scroll.pos >= shown else line.unreached

    async def openOnEditor(self):
        if self.current.lib is None: return VimLike.Parser.Error(["err: no playing song to edit lyrics from"])
        rp = self.main.mainlib.realpath(self.current.lib.kind.flrc)
        if rp is None: return VimLike.Parser.Error(["err: can only edit local songs"])
        log = self.main.broadcast("(lrc->openOnEditor) updating lrc timestamp")
        await self.current.lib.kind.songCreateAsync(self.main.mainlib, log=log, lrc=ctime())
        self.main.runAsync(asyncio.create_subprocess_exec(
            "gedit", rp,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL), context=log)

    def lrcstep(self, elapsed):
        if self.onSync or not self.current.lrcs: return  # auto-scrolling doesn't apply
        if self.synced >= len(self.current.lrcs) or self.current.lrcs[self.synced].ts > elapsed:  # we are ahead of the song -> reset
            self.synced = -1
        while (self.synced+1 < len(self.current.lrcs)) and (self.current.lrcs[self.synced+1].ts <= elapsed):
            self.synced += 1
        if self.scroll.pos != self.synced:  # update scroll if it has moved
            if time.time() - Lyrics.MAXCOOLDOWN > self.navcooldown:  # if on cooldown, don't snap
                self.scroll.scrollSet(self.synced)

    async def refreshAsync(self, log, key=None, solfeo=None):  # lookup LRC file and parse it if it has changed
        newone = SimpleNamespace(
            key=self.current.key if key is None else key%12,
            lib=None if self.main.playback.metadata is None else self.main.playback.metadata.song,
            solfeo=self.current.solfeo if solfeo is None else solfeo,
            lrcs=[])

        if (newone.lib is None) or not await self.main.mainlib.fileExists(newone.lib.kind.flrc):  # no lyrics to fetch
            log(f"no LRC source found", error=True)
        else:  # -> fetch and process lyrics
            logLRC = log(f"(lrc) reloading lyrics for song '{newone.lib.name}'...")
            buff = b''
            async with self.main.mainlib.readstream(newone.lib.kind.flrc) as lrcfileReader:
                while (chunk := await lrcfileReader(LibObj.CHUNKSIZE)):
                    buff += chunk
            lrcraw = buff.decode('utf-8')
            annotations = []
            maxlength = 0
            for i in lrcraw.split('\n'):
                if i[0:1] == "<":
                    tag = i[1:9]
                    if 'bridge' in tag: style = Lyrics.STYLE_BRIDGE
                    elif 'chorus' in tag: style = Lyrics.STYLE_CHORUS
                    elif 'verse' in tag: style = Lyrics.STYLE_VERSE
                    elif 'other' in tag: style = Lyrics.STYLE_OTHER
                    elif 'text' in tag: style = Lyrics.STYLE_NORMAL
                    else:
                        logLRC(f"ignored unknown tag '{tag}' in LRC source", error=True)
                        style = Lyrics.STYLE_NORMAL
                    if not i[9:10] == ">": continue
                    ly = i[10:]
                    if style != Lyrics.STYLE_NORMAL:
                        ly = Lyrics.processNote(newone.key, newone.solfeo, ly)
                    annotations.append((style, ly, i))
                    maxlength = max(maxlength, len(ly))
                elif i[0:1] == "[":
                    mm = i[1:3]
                    if not mm.isdigit(): continue
                    mm = int(mm)
                    if i[3:4] != ":": continue
                    ss = i[4:6]
                    if not ss.isdigit(): continue
                    ss = int(ss) + mm*60
                    if i[6:7] != ".": continue
                    xx = i[7:9]
                    if not xx.isdigit(): continue
                    xx = int(xx)
                    milis = 1000*ss + 10*xx
                    if i[9:10] != "]": continue
                    ly = i[10:]
                    annotations.append((Lyrics.STYLE_NORMAL, ly, None))
                    maxlength = max(maxlength, len(ly))
                    for (style, display, rawtag) in annotations:
                        textw = Text(display.ljust(maxlength), align='center')
                        newone.lrcs.append(SimpleNamespace(  # build lyric
                            ts = milis,
                            display = display,
                            rawtag = rawtag,
                            styled = textw.withStyle(style),
                            unreached = textw.withStyle(Lyrics.STYLE_UNREACHED)))
                    annotations = []
                    maxlength = 0

        oldpos = self.scroll.pos
        # atomic update (no await) so scroll doesn't get half-states
        self.widget.title = "LRC" + ("" if newone.key == 0 else f" (key at {newone.key-12})") + ("" if newone.lrcs else " (no source)")
        self.widget.draw()
        self.current = newone
        self.navcooldown = 0
        self.scroll.size = len(newone.lrcs)
        self.scroll.scrollSet(min(oldpos, self.scroll.size-1))

    def onkey(self, key):
        if key == '.': return self.pageparser
        elif key == 'w':
            for i in range(len(self.current.lrcs)):
                self.scroll.scrollUp    ()
                if (not self.scroll.onScroll()) or self.current.lrcs[self.scroll.pos].rawtag is None: break
            self.navcooldown = time.time()
        elif key == 's':
            for i in range(len(self.current.lrcs)):
                self.scroll.scrollDown()
                if (not self.scroll.onScroll()) or self.current.lrcs[self.scroll.pos].rawtag is None: break
            self.navcooldown = time.time()
        elif key == 'd':
            if self.scroll.onScroll() and self.current.lrcs[self.scroll.pos].rawtag is None:
                self.main.playback.seekToMilis(self.current.lrcs[self.scroll.pos].ts)
        elif key == K.RETURN:
            while self.onSync:
                if self.onSync.index == len(self.current.lrcs):  # sync finished
                    return VimLike.Parser.Confirm("all lyrics timed; write buffer?", then=lambda log=self.onSync.log:
                        self.main.runAsync(self.endsyncAsync(), context=log))
                else:
                    lrc = self.current.lrcs[self.onSync.index]
                    if lrc.rawtag is None:
                        elapsed = self.main.playback.player.get_time()
                        minutes, remainder = divmod(elapsed, 60_000)
                        seconds, milliseconds = divmod(remainder, 1_000)
                        ts = f"[{minutes:02d}:{seconds:02d}.{milliseconds // 10:02d}]"
                        line = ts + lrc.display  # timed line -> change timestamp
                    else:
                        line = lrc.rawtag  # annotation (not modified)
                    self.onSync.hook.feed((line + "\n").encode('utf-8'))
                    self.onSync.log(f"buffer <- {line}")
                    self.scroll.scrollSet(self.onSync.index)
                    self.onSync.index += 1
                    if lrc.rawtag is None: break

class Stats(Page):
    STYLE_NORMAL = {
        "ST:Date": (Color.MAGENTA, Color.BLACK),
        "ST:Period": (Color.CYAN, Color.BLACK),
        "ST:Error": (Color.RED, Color.BLACK),
    }
    STYLE_FOCUSED = {
        "ST:Date": (Color.BLACK, Color.WHITE),
        "ST:Period": (Color.BLACK, Color.WHITE),
        "ST:Error": (Color.RED, Color.WHITE),
    }

    def fetch(self, i):
        if not self.items: raise Exception("Scroll not ready!")
        e = self.items[i]
        return e.wfocused if self.scroll.pos == i else e.wnormal
    def __init__(self, main, sourcelib, uuid, breadcrumb):
        self.main = main
        self.sourcelib = sourcelib
        self.pl = uuid

        self.parameters = {
            "begin": SimpleNamespace(name="Lower (from) limit: ", type="date", removable=False, value=None),
            "stop": SimpleNamespace(name="Upper (until) limit: ", type="date", removable=False, value=None),
            "period": SimpleNamespace(name="Bucket length: ", type="period", removable=False, value=0)
        }
        self.items = None
        self.scroll = List(self.fetch, 0)

        self.widget = Box(self.scroll, title = f"Statistic launcher - {breadcrumb}")
        self.widget.page = self
        self.pageparser = VimLike.Parser.Choice({
            'e': ("edit parameter", lambda:
                self.editParameter(self.items[self.scroll.pos].parameter)
                if self.scroll.onScroll() else VimLike.Parser.Error(["err: no parameter selected"])),
            'x': ("run", lambda: self.main.runAsync(self.quickCount()))
        })
        self.reloadScroll()

    def reloadScroll(self):
        self.items = []
        for k,v in self.parameters.items():
            if v.type == "date":
                w = (Container(False)
                    .add(.3, Text(v.name, "ST:Date"))
                    .add(.7, Text(dateHuman(v.value) if v.value is not None else "None", "ST:Date"))
                    .ready())
            elif v.type == "period":
                w = (Container(False)
                    .add(.3, Text(v.name, "ST:Period"))
                    .add(.7, Text(periodHuman(v.value), "ST:Period"))
                    .ready())
            else:
                raise Exception(f"Unknown parameter type for parameter <{v}>")

            self.items.append(SimpleNamespace(
                wnormal = w.withStyle(Stats.STYLE_NORMAL),
                wfocused = w.withStyle(Stats.STYLE_FOCUSED),
                parameter = k
            ))
        self.scroll.size = len(self.items)
        self.scroll.scrollSet()

    def modifyValue(self, v, newvalue):
        v.value = newvalue
        self.reloadScroll()
    def editParameter(self, k):
        v = self.parameters[k]
        if v.type == "date":
            return ParseDate("date", lambda ts: self.modifyValue(v, ts))
        elif v.type == "period":
            return ParsePeriod("length", lambda period: self.modifyValue(v, period))
        else:
            raise Exception(f"Unknown parameter type for parameter <{v}>")

    async def quickCount(self):
        log = self.main.broadcast(f"(stats->run) fetching stats...")
        period = self.parameters["period"].value
        until = self.parameters["stop"].value or time.time()
        cap = self.parameters["begin"].value or 0  # TODO: use cap!!
        if period == 0:
            log(f"period length cannot be zero!", error=True)
            return
        # TODO: put this newWindow outside async function!
        new = self.main.newWindow(Static(self, title="Loading...", getparser=lambda entry: VimLike.Parser.Error(["err: nothing to do"])))

        size = await self.sourcelib.processor.getCountAsync(log, self.pl)
        pe = await Playlist.FindLatestAsync(self.sourcelib, self.pl, log, until)  # find highest index inside first bucket (normally playlist's latest element)
        while pe:
            until -= period  # move to older bucket
            if pe.date < until:  # older than bucket start -> bucket is empty
                blen = 0
            else:
                curr = pe.index
                pe = await Playlist.FindLatestAsync(self.sourcelib, self.pl, log, until, tMax=curr)  # find latest element older than current bucket (possibly None)
                # tMax=curr means curr (and above) are not checked, since they were returned by more recent calls to FindLatestAsync.
                blen = curr - (pe.index if pe else 0)

            p = round(100*blen/size, 1)
            new.addEntry(Text(f"Until {dateHuman(until + period)} -> {blen} elements added ({p}% of whole playlist)"))

        new.setTitle(f"Scan completed successfully.")

    def onkey(self, key):
        if key == '.': return self.pageparser
        elif key == 'w': self.scroll.scrollUp()
        elif key == 's': self.scroll.scrollDown()


class Playlist(Page):
    Refreshing = Text("loading list...")
    Failed = Text("error fetching data!")
    Loading = Text("loading...").withStyle({"Text": (Color.YELLOW, Color.BLACK)})

    STYLE_NORMAL = {
        "PE:Other": (Color.WHITE, Color.BLACK),
        "PE:Song": (Color.WHITE, Color.BLACK),
        "PE:Error": (Color.RED, Color.BLACK),
        "PE:Playlist": (Color.MAGENTA, Color.BLACK),
        "PE:Loading": (Color.YELLOW, Color.BLACK),
        "PE:InClipboard": (Color.YELLOW, Color.BLACK)
    }
    STYLE_FOCUSED = {
        "PE:Other": (Color.BLACK, Color.WHITE),
        "PE:Song": (Color.BLACK, Color.WHITE),
        "PE:Error": (Color.RED, Color.WHITE),
        "PE:Playlist": (Color.BLACK, Color.WHITE),
        "PE:Loading": (Color.BLACK, Color.WHITE),
        "PE:InClipboard": (Color.YELLOW, Color.WHITE)
    }

    clipboard = set()  # global to all Playlist instances!

    def __init__(self, main, sourcelib): 
        self.main = main
        self.sourcelib = sourcelib
        self.scroll = List(self.fetch, 0)
        self.wrapper = Wrapper(Playlist.Refreshing)
        self.widget = Box(self.wrapper)
        self.widget.page = self
        self.navlock = asyncio.Lock()
            # lock to prevent interleaving push, pop, and refresh.
        self.tracked = []  # NOTE: should only be accessed with navlock
        self.current = None

        self.pageparser = VimLike.Parser.Choice({
            'i': ("seek to index", VimLike.Parser.Digit("index to seek", self.seekToId)),
            'f': ("search", VimLike.Parser.String(
                "targets (compose with spaces) (special ones: \\err, \\lrc, \\uuid[], \\auth[])", lambda s:
                    self.main.runAsync(self.searchAsync(s)))),
            'd': ("find by date", ParseDate(
                "date cap (find latest older than it)", lambda ts:
                    self.main.runAsync(self.gotoLatestAsync(ts)))),
            'p': ("playback options", VimLike.Parser.Choice({
                'p': ("play element (sequential)", lambda:
                    self.main.runAsync(self.playSelectedAsync(False))),
                'r': ("play element (shuffled)", lambda:
                    self.main.runAsync(self.playSelectedAsync(True)))
            })),
            ' ': ("toggle element on clipboard", lambda:
                self.main.runAsync(self.toggleSelectedToClipboardAsync())),
            's': ("clipboard options", VimLike.Parser.Choice({
                'v': ("paste all to this playlist", lambda:
                    VimLike.Parser.Confirm(f"confirm (add {len(Playlist.clipboard)} elements)", then=lambda:
                        self.main.runAsync(self.dumpClipboardAsync()))),
                'x': ("clear", self.clearClipboard),
                's': ("select all elements below (stops if another selected is found)", lambda:
                    self.main.runAsync(self.addAllToClipboardAsync(stop=True))),
                'a': ("select all elements below", lambda:
                    self.main.runAsync(self.addAllToClipboardAsync(stop=False))),
                'b': ("bump all in clog", VimLike.Parser.Confirm("are you sure? this will reset exclusions!", then=lambda:
                    self.main.runAsync(self.bumpClipboardAsync())))
            })),
            'e': ("element options", VimLike.Parser.Choice({
                'n': ("rename element", self.startRename),
                'y': ("download song from web", VimLike.Parser.String("link", lambda link:
                    self.main.runAsync(self.downloadSelectedAsync(link)))),
                'x': ("delete element contents from library", VimLike.Parser.Confirm("confirm global removal (this cannot be undone!)", then=lambda:
                    self.main.runAsync(self.freeSelectedAsync()))),
                'c': ("fetch song from local file", VimLike.Parser.String("raw path", lambda path:
                    self.main.runAsync(self.cloneSelectedAsync(path)))),
                'u': ("show element's debug information", lambda:
                    self.main.runAsync(self.inspectSelectedAsync()))
            })),
            '+': ("create new element in current playlist", VimLike.Parser.Choice({
                's': ("song element", VimLike.Parser.Confirm("confirm", lambda:
                    self.main.runAsync(self.newElementAsync(ESong)))),
                'l': ("playlist element", VimLike.Parser.Confirm("confirm", lambda:
                    self.main.runAsync(self.newElementAsync(EList))))
            })),
            '-': ("pop element from playlist",
                VimLike.Parser.Confirm("are you sure?", then=lambda:
                    self.main.runAsync(self.popSelectedAsync()))),
            'l': ("library options", VimLike.Parser.Choice({
                'r': ("clear library's cache", lambda:
                    self.main.runAsync(self.clearCache()))
            })),
            'k': ("open stats window for this playlist", lambda:
                self.main.newWindow(Stats(self.main, self.sourcelib, self.current, self.widget.title)) and None)
        })

    def startRename(self):
        asyncData = asyncio.Future()
        log = self.main.broadcast(f"(playlist->rename) fetching original name")
        async def collectNameAndSelected():
            try:
                pe = await self.getSelectedAsync(log)
                for i in pe.lib.name: self.main.vim.onkey(i)
            except Exception as e:
                log(f"(playlist->rename) error getting name of element ({e})", error=True)
            asyncData.set_result(log)

        self.main.runAsync(collectNameAndSelected(), context=log)
        return VimLike.Parser.String("new name", lambda newname:
            self.main.runAsync(self.renameAsync(asyncData, newname), context=log))

    async def clearCache(self):  # clear cache
        self.sourcelib.processor.cachedict.clear()
        log = self.main.broadcast(f"(playlist->clearCache) cache cleared")
        self.main.refreshSync(log, Playlist)

    def fetch(self, shown):
        e = self.sourcelib.processor.getBoxSync(self.main.broadcast, self.current, self.scroll.size - shown)
        return e.wfocused if self.scroll.pos == shown else e.wnormal

    # Navigation functions
    async def pushHome(self):
        await self.pushAsync(await GetHome(self.main.broadcast, self.main.mainlib))
    async def pushAsync(self, uuid, index=None):
        async with self.navlock:
            if self.current:
                self.tracked.append((self.current, self.scroll.size - self.scroll.pos))
            log = self.main.broadcast(f"(playlist->navigation) descending into {uuid.hex()}")
            await self.setlistAsyncLocked(log, uuid, index)
    async def popAsync(self):
        async with self.navlock:
            if len(self.tracked) < 1: return
            uuid, pos = self.tracked.pop()
            log = self.main.broadcast(f"(playlist->navigation) ascending back to parent")
            await self.setlistAsyncLocked(log, uuid, pos)
    async def refreshAsync(self, log):
        async with self.navlock:
            await self.setlistAsyncLocked(log, self.current, self.scroll.size - self.scroll.pos)
    async def setlistAsyncLocked(self, log, uuid, index):  # NOTE: should only be called with navlock
        self.wrapper.swap(Playlist.Refreshing)
        log = log(f"(playlist->setlist) loading playlist data")
        try:
            breadcrumb = self.sourcelib.displayName
            lib = None
            for i, _ in self.tracked + [(uuid, None)]:
                lib = await self.sourcelib.processor.getLibAsync(log, i)
                breadcrumb += lib.name + "/"
            log(f"constructed breadcrumb path -> {breadcrumb}")

            assert (lib is not None)
            size = await self.sourcelib.processor.getCountAsync(log, lib.uuid)
            log(f"found size of playlist {uuid.hex()} to be {size} elements")
            breadcrumb = f"{size} element(s) in " + breadcrumb

        except Exception as e:
            self.wrapper.swap(Playlist.Failed)
            log(traceback.format_exc(), error=True)

        else:  # atomic update (no awaits in between) so scroll doesn't get half-states
            self.widget.title = breadcrumb
            self.widget.draw()
            self.current = uuid
            self.scroll.size = size
            self.scroll.scrollSet(-1 if index is None else max(-1, self.scroll.size - index))
            self.wrapper.swap(self.scroll)

    # General functions
    def seekToId(self, index):
        if (index == 0):
            self.scroll.scrollSet()
        elif 1 <= index <= self.scroll.size:
            self.scroll.scrollSet(self.scroll.size - index)
    async def searchAsync(self, words):
        log = self.main.broadcast(f"(playlist->search) searching for target: {words}")
        pl = self.current
        targets = words.lower().split()
        lastPos = self.scroll.pos
        for index in range(self.scroll.size - self.scroll.pos - 1, 0, -1):
            if self.current != pl: break  # search aborted I guess
            if self.scroll.pos != lastPos: break  # search aborted for sure
            self.seekToId(index)
            lastPos = self.scroll.pos
            _, pe = await asyncio.gather(
                asyncio.sleep(0.001),  # sleep 1ms between elements to allow screen to respond
                self.sourcelib.processor.getPeAsync(log, pl, index))
            if pe is None: continue
            name = pe.lib.name.lower().replace(' ', '') if hasattr(pe.lib, 'name') else ""
            for target in targets:
                invert = True
                if target[0] == "!":    
                    invert = False
                    target = target[1:]
                if invert != (target == '\\err' and isinstance(pe.lib.kind, ESong) and (not await self.sourcelib.fileExists(pe.lib.kind.fsong))
                        or target == '\\lrc' and isinstance(pe.lib.kind, ESong) and (await self.sourcelib.fileExists(pe.lib.kind.flrc))
                        or target[:5] == '\\auth' and pe.auth.hex() == target[5:]
                        or target[:5] == '\\uuid' and pe.lib.uuid.hex() == target[5:]
                        or target in name):
                    break  # target does not match -> keep looking
            else:  # match found!
                break
        else:
            self.scroll.scrollSet(-1)
            log(f"No match found!", error=True)

    # finds index of newest element strictly less than given date; returns None if none found, pe otherwise
    @staticmethod
    async def FindLatestAsync(sourcelib, pl, log, date: int, tMax=None, tMin=None):
        log = log(f"locating latest element older than {date}")
        if tMax is None: tMax = await sourcelib.processor.getCountAsync(log, pl)+1  # not included
        if tMin is None: tMin = 1  # included
        while tMin < tMax:
            pe = await sourcelib.processor.getPeAsync(log, pl, (tMin + tMax)//2)
            if pe is None: return  #  TODO: what do we do here?
            if pe.date < date:  # still old (a valid target); use as new minimum
                if tMin == pe.index: return pe  # only choice -> return it
                tMin = pe.index  # otherwise, keep it as valid target and continue
            else:  # too recent (not a valid target); shrink length to exclude it and later ones
                tMax = pe.index

    async def gotoLatestAsync(self, ts):
        log = self.main.broadcast(f"(playlist->findLatest) searching for date target {ts}")
        pe = await Playlist.FindLatestAsync(self.sourcelib, self.current, log, ts)
        if pe is None: log(f"No match found!", error=True)
        else: self.seekToId(pe.index)

    async def getSelectedAsync(self, log):  # Note: will raise if no element is selected!
        pe = await self.sourcelib.processor.getPeAsync(log, self.current, self.scroll.size - self.scroll.pos) if self.scroll.onScroll() else None
        if pe is None: raise Exception("no element selected!")
        return pe
    async def inspectSelectedAsync(self):
        logFetch = self.main.broadcast(f"(playlist->inspect) fetching element data")
        pe = await self.getSelectedAsync(logFetch)
        try:
            async with self.sourcelib.clog.transaction():
                fenwick_index = await self.sourcelib.clog.getPos(pe.lib.uuid)
                token = hex(await self.sourcelib.clog.getToken(fenwick_index))
        except Clog.ElementNotFound:
            fenwick_index = token = "(not in clog)"
        logFetch("element contents: " + await pe.lib.kind.diagnose())
        logFetch("local clog version: " + token)
        logFetch("local clog index: " + str(fenwick_index))
        logFetch("UUID: " + pe.lib.uuid.hex())
        logFetch("name: " + pe.lib.name)
    async def playSelectedAsync(self, isRandomMode=False):
        self.main.playback.randomseed = int(time.time()) if isRandomMode else None
        log = self.main.broadcast(f"(playlist->playSelected) playing selected element")
        if not self.scroll.onScroll(): return None
        await self.main.playback.playAsync(log, self.current, self.scroll.size - self.scroll.pos)
    async def openSelectedAsync(self):
        pe = await self.getSelectedAsync(self.main.broadcast)
        if not isinstance(pe.lib.kind, EList): return
        await self.pushAsync(pe.lib.uuid)
    async def freeSelectedAsync(self):
        pe = await self.getSelectedAsync(self.main.broadcast)
        log = self.main.broadcast(f"(playlist->free) removing contents of '{pe.lib.name}'")
        await pe.lib.kind.deleteContents(self.sourcelib, log)
        pe.lib.sid = "PE:Error"
        if pe.lib.share.body.sid != "PE:InClipboard": pe.lib.share.body.sid = "PE:Error"
        pe.lib.share.draw()

    async def copySong(self, logCopy, pe, path):
        assert (isinstance(pe.lib.kind, ESong))
        with open(path, 'rb') as source:
            await self.sourcelib.updateSync(pe.lib.kind.fsong, source, offset = 0, truncate=True)
        await pe.lib.kind.songCreateAsync(self.sourcelib, log=logCopy, song=ctime())
        size = await self.sourcelib.getbytes(pe.lib.kind.fsong)
        logCopy(f"copied '{pe.lib.name}' with size of {size // 1024} KiB")
        pe.lib.sid = "PE:Song"
        if pe.lib.share.body.sid != "PE:InClipboard": pe.lib.share.body.sid = "PE:Song"
        pe.lib.share.draw()
    async def cloneSelectedAsync(self, path):
        log = self.main.broadcast(f"(playlist->clone) copying song")
        pe = await self.getSelectedAsync(log)
        if not isinstance(pe.lib.kind, ESong): return
        await self.copySong(log, pe, path)
    async def downloadSelectedAsync(self, link):
        log = self.main.broadcast(f"(playlist->download) downloading song")
        pe = await self.getSelectedAsync(log)
        if not isinstance(pe.lib.kind, ESong):
            log(f"can only download Song elements!", error=True)
            return

        path = "ytdl_" + pe.lib.kind.fsong + ".m4a"
        process = await asyncio.create_subprocess_exec(
            "yt-dlp",
            "--no-playlist",
            "-f", "bestaudio[ext=m4a]/bestaudio",
            "--extract-audio",
            "--audio-format", "m4a",
            "-o", path,
            link,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        
        async def stream_output(stream, isError):
            while (line := await stream.readline()):
                text = line.decode(errors="replace")
                log(text.strip(), error=isError)

        await asyncio.gather(
            stream_output(process.stdout, False),
            stream_output(process.stderr, True)
        )
        return_code = await process.wait()
        if process.returncode != 0:
            log(f"failed to download {pe.lib.name}!", error=True)
        else:
            # note: 'try' used here to make sure temp file is deleted even if something goes wrong
            try:
                await self.copySong(log, pe, path)
            finally:
                os.remove(path)
    async def popSelectedAsync(self):
        log = self.main.broadcast(f"(playlist->popSelected) removing element from playlist...")
        pe = await self.getSelectedAsync(log)
        listlib = await self.sourcelib.processor.getLibAsync(log, self.current)
        await self.sourcelib.processor.removeElement(log, listlib, [pe])

    async def renameAsync(self, asyncData, newname):
        log = await asyncData
        pe = await self.getSelectedAsync(log)
        e = newname.encode('utf-8')
        if len(e) >= Library.BytesName:
            return  # name is too long
        async with self.sourcelib.clog.batch(log):
            await self.sourcelib.clog.bump(log, pe.lib.uuid)
        await self.sourcelib.updateSync(pe.lib.kind.fname, io.BytesIO(ctime() + e), offset = 0, truncate=True)
        # update cached values
        pe.lib.name = newname
        pe.lib.share.body.text = newname
        pe.lib.share.draw()
    async def newElementAsync(self, kindclass):
        log = self.main.broadcast(f"(playlist->new) creating new element")
        lib = await self.sourcelib.processor.getLibAsync(log, self.current)
        uuid = await self.sourcelib.newElement(log, kindclass)
        if uuid is None:
            log(f"Failed to create a new element. Try again.", error=True)
        else:
            await self.sourcelib.processor.addToPlaylist(log, lib, uuid)

    # Clipboard functions
    def pushClipboard(self, pe):
        Playlist.clipboard.add(pe.lib.uuid)
        pe.lib.share.body.sid = "PE:InClipboard"
        pe.lib.share.draw()
    def popClipboard(self, uuid=None):
        if uuid is None:
            if not Playlist.clipboard: return
            uuid = Playlist.clipboard.pop()
        else:
            Playlist.clipboard.remove(uuid)
        k = str(uuid) + "::lib"
        if k in self.sourcelib.processor.cachedict:
            try:
                i = self.sourcelib.processor.cachedict[k].result()
            except asyncio.InvalidStateError:
                pass
            else:
                i.share.body.sid = i.sid
                i.share.draw()
        return uuid
    def clearClipboard(self):
        while self.popClipboard(): pass
    async def dumpClipboardAsync(self):
        log = self.main.broadcast(f"(playlist->dumpClipboard) adding {len(Playlist.clipboard)} elements from clipboard...")
        lib = await self.sourcelib.processor.getLibAsync(log, self.current)
        while (uuid := self.popClipboard()):
            await self.sourcelib.processor.addToPlaylist(log, lib, uuid)
    async def toggleSelectedToClipboardAsync(self):
        pe = await self.getSelectedAsync(self.main.broadcast)
        if pe.lib.uuid in Playlist.clipboard:
            self.popClipboard(pe.lib.uuid)
        else:
            self.pushClipboard(pe)
        self.scroll.scrollDown()
    async def addAllToClipboardAsync(self, stop):
        pl = self.current
        startAt = self.scroll.size - self.scroll.pos
        log = self.main.broadcast(f"(playlist->addAllToClipboard) copying elements below {startAt} to clipboard...")
        for index in range(startAt-1, 0, -1):
            pe = await self.sourcelib.processor.getPeAsync(log, pl, index)
            if pe is None: continue
            if stop and pe.lib.uuid in Playlist.clipboard:
                break
            self.pushClipboard(pe)
    async def bumpClipboardAsync(self):
        log = self.main.broadcast(f"(playlist->bumpClipboard) correcting versions...")
        async with self.sourcelib.clog.batch(log):
            while (uuid := self.popClipboard()):
                await self.sourcelib.clog.bump(log, uuid)

    def onkey(self, key):
        if key == '.': return self.pageparser
        elif key == 'w': self.scroll.scrollUp()
        elif key == 's': self.scroll.scrollDown()
        elif key == 'd': self.main.runAsync(self.openSelectedAsync())
        elif key == 'a': self.main.runAsync(self.popAsync())

class LibraryPlaylist(Playlist):  # TODO: beautify caching
    """
        Restricted version of Playlist where navlock, current and tracked are not defined.
        .pageparser is modified so that some methods are not accessible, and others reimplemented.
    """

    async def loadBoxAsyncHelper(self, log, index, box):
        try:
            async with self.sourcelib.clog.batch(log):
                #if index > listdata.size:
                #    raise Exception(f"error: out of bounds element for playlist {listuuid.hex()} (i{index}/{size})")
                size = await self.sourcelib.clog.getRows()
                offset = (index-1)*Clog.BytesPerRow
                row = await self.sourcelib.readAt('clog', offset, Clog.BytesPerRow)
                uuid = row[:Clog.NonceOffset]
                lib = await self.sourcelib.processor.getLibAsync(log, uuid)
                box.pe.set_result(SimpleNamespace(lib=lib))

                tleft = str(index).rjust(len(str(size))) + "  "
                box.wbase.swap(lib.share.fork()
                    .addFixedLeft(len(tleft), Text(tleft, "PE:Other")))
        except Exception as e:
            box.pe.set_exception(e)
            box.wbase.swap(Text(str(box.pe.exception()), sid="PE:Error"))
    def getBoxSyncHelper(self, log, index):
        if index < 1: raise Exception("Element must be at least 1")
        if index not in self.clogcachedict:
            wrap = Wrapper(Playlist.Loading)
            box = SimpleNamespace(
                wbase = wrap,
                wnormal = wrap.withStyle(Playlist.STYLE_NORMAL),
                wfocused = wrap.withStyle(Playlist.STYLE_FOCUSED),
                pe = asyncio.Future())
            self.main.runAsync(self.loadBoxAsyncHelper(log, index, box), context=log)
            self.clogcachedict[index] = box
        return self.clogcachedict[index]

    def __init__(self, main, sourcelib):  # (main is overriden)
        self.main = main
        self.sourcelib = sourcelib
        self.scroll = List(self.fetch, 0)
        self.wrapper = Wrapper(Playlist.Refreshing)
        self.widget = Box(self.wrapper, title=self.sourcelib.displayName)
        self.widget.page = self

        self.clogcachedict = {}

        self.pageparser = VimLike.Parser.Choice({
            'i': ("seek to index", VimLike.Parser.Digit("index to seek", self.seekToId)),
            ' ': ("toggle element on clipboard", lambda:
                self.main.runAsync(self.toggleSelectedToClipboardAsync())),
            'd': ("find by uuid", VimLike.Parser.String(
                "uuid to search", lambda ts:
                    self.main.runAsync(self.gotoUuidAsync(ts)))),
            'l': ("library options", VimLike.Parser.Choice({
                'r': ("clear library's cache", lambda:
                    self.main.runAsync(self.clearCache()))
            }))
        })

    def fetch(self, shown):
        e = self.getBoxSyncHelper(self.main.broadcast, self.scroll.size - shown)
        return e.wfocused if self.scroll.pos == shown else e.wnormal

    async def gotoUuidAsync(self, target):
        log = self.main.broadcast(f"(playlist->findUuid) searching for uuid target {target}")
        try:
            uuid = bytes.fromhex(target)
        except:
            log(f"invalid uuid string '{target}'", error=True)
            return
        async with self.sourcelib.clog.batch(log):
            tMax = await self.sourcelib.clog.getRows()
        tMin = 0  # newest valid candidate so far (0 if none found yet)
        while tMin < tMax:
            pivot = (tMin + tMax + 1)//2
            log(f"searching index {pivot}...")
            pe = await self.getBoxSyncHelper(log, pivot).pe
            if pe is None: return  #  TODO: what do we do here?
            if pe.lib.uuid == uuid:
                self.seekToId(pivot)
                return
            elif BtI(pe.lib.uuid) < BtI(uuid):  # still old (a valid target); use as new minimum
                tMin = pivot
            else:  # too recent (not a valid target); shrink length to exclude it and later ones
                tMax = pivot - 1
        log(f"No match found!", error=True)

    async def refreshAsync(self, log):
        self.wrapper.swap(Playlist.Refreshing)
        async with self.sourcelib.clog.batch(log):
            size = await self.sourcelib.clog.getRows()
        # atomic update (no awaits in between) so scroll doesn't get half-states
        self.scroll.size = size
        self.scroll.scrollSet()
        self.wrapper.swap(self.scroll)

    async def getSelectedAsync(self, log):  # Note: will raise if no element is selected!
        if not self.scroll.onScroll(): raise Exception("no element selected!")
        return await self.getBoxSyncHelper(log, self.scroll.size - self.scroll.pos).pe

    async def openSelectedAsync(self, window):
        pe = await self.getSelectedAsync(self.main.broadcast)
        if not isinstance(pe.lib.kind, EList): return
        await window.pushAsync(pe.lib.uuid)

    def onkey(self, key):
        if key == '.': return self.pageparser
        elif key == 'w': self.scroll.scrollUp()
        elif key == 's': self.scroll.scrollDown()
        elif key == 'd': self.main.runAsync(self.openSelectedAsync(self.main.newWindow(Playlist(self.main, self.sourcelib))))


class Main:
    def __init__(self, libpath):
        self.mainlib = KadProcessor(self).onto(LibObjLocal(libpath, readonly=False))
        self.playback = Playback(self)
        self.windowparser = VimLike.Parser.Choice({
            'h': ("open home playlist", lambda:
                self.runAsync(self.newWindow(Playlist(self, self.mainlib)).pushHome())),
            'p': ("open playing", lambda:
                self.runAsync(self.newWindow(Playlist(self, self.mainlib))
                    .pushAsync(self.playback.metadata.playdata[0], self.playback.metadata.playdata[1]))
                if self.playback.metadata else None),
            'l': ("lyrics window", lambda:
                self.newWindow(Lyrics(self)) and None),
            'n': ("start networking service", lambda:
                VimLike.Parser.Confirm("start service?", then=lambda: self.runAsync(Networking.GoOnlineAsync(self)))
                if Networking.Server is None else VimLike.Parser.Error(["err: service is already running!"])),
            'm': ("synchronise a local library", VimLike.Parser.String("raw path (warning: syncing a corrupted library can corrupt yours!)", lambda p:
                self.newWindow(MergeWindow(self,
                    KadProcessor(self).onto(LibObjLocal(p, readonly=False)))) and None)),
            'i': ("open library inspector", lambda:
                self.runAsync(self.newWindow(LibraryPlaylist(self, self.mainlib)).refreshAsync(self.broadcast)))
        })

    def runAsync(self, cor, callback=None, context=None):
        async def runtask():
            try:
                await cor
            except Exception as e:
                (context or self.broadcast)(traceback.format_exc(), error=True)
            finally:
                if callback: callback()
        self.async_loop.create_task(runtask())

    def refreshSync(self, log, t):
        for i in self.pager.pages:
            if isinstance(i.page, t):
                self.runAsync(i.page.refreshAsync(log), context=log)

    def onkey(self, key):
        if self.pager.onkeyIsNormal(key, self.pager.active().page.onQuit):
            if key == 'W':
                return self.windowparser
            elif key in ['S', 'A', 'D']:
                return VimLike.Parser.Error(["did you mean to type lowercase?"])
            elif key == ' ':
                self.playback.playpause()
            elif key == 'v': return VimLike.Parser.Digit("volume level (0..100)", lambda d: self.playback.setVolume(self.broadcast, fix=d))
            elif key == '+': self.playback.setVolume(self.broadcast, add=10)
            elif key == '-': self.playback.setVolume(self.broadcast, add=-10)
            elif key == K.LEFT: self.playback.jump(milis=-5000)
            elif key == K.RIGHT: self.playback.jump(milis=5000)
            elif key == 'j': self.playback.skip(backwards=True)
            elif key == 'k': self.playback.skip()
            elif key == 'm':
                def setMode(m):
                    self.playback.randomseed = None if m == 0 else m
                return VimLike.Parser.Digit("set random seed (0 for sequential play)", then=lambda d: setMode(d))
            else:
                return self.pager.active().page.onkey(key) or None

    def safeKey(self, key):
        try:
            self.vim.onkey(key)
        except Exception as e:
            self.broadcast(traceback.format_exc(), error=True)
    def safeBeat(self):
        try:
            self.playback.beat()
        except Exception as e:
            self.broadcast(traceback.format_exc(), error=True)

    def newWindow(self, page):
        self.pager.pushPage(page.widget)
        return page
    async def appInit(self, screen):
        self.async_loop = asyncio.get_running_loop()

        self.logroot = Logbox(self)
        self.broadcast = self.logroot.broadcast
        self.pager = PageLike(self.logroot.widget)
        try:
            p = Playlist(self, self.mainlib)
            await p.pushHome()
        except NoHome:
            self.broadcast("A home playlist could not be loaded. Try opening the library to inspect its contents", error=True)
        else:
            self.newWindow(p)

        self.vim = VimLike(
            inner = self.pager.widget.withStyle({
                "Box": (Color.WHITE, Color.BLACK),
                "List": (Color.WHITE, Color.BLACK),
                "Text": (Color.WHITE, Color.BLACK)
            }),
            mainparser = VimLike.Parser(
                sid = "Vim:Idle",
                then = self.onkey,
                rows = ["[.] actions, [wasd] navigation, [W] new tab, [+-v] volume control, [jkm] playback control"]))
        screen.beat = self.safeBeat
        screen.onkey = self.safeKey
        return self.vim.widget.withStyle({
                "Vim:Idle": (Color.WHITE, Color.BLACK),
                "Vim:Hints": (Color.WHITE, Color.BLACK),
                "Vim:ActionChoice": (Color.YELLOW, Color.BLACK),
                "Vim:ActionError": (Color.RED, Color.BLACK),
                "Vim:ActionNumeric": (Color.CYAN, Color.BLACK),
                "Vim:ActionConfirm": (Color.GREEN, Color.BLACK),
                "Vim:ActionString": (Color.MAGENTA, Color.BLACK)
            }).addFixedBelow(3, self.playback.widget)

# decorator that can be added to expensive asyn functions to make them cached
def simplecached(suffix):
    def outer(func):
        async def inner(self, log, key):
            k = str(key) + suffix
            if k not in self.cachedict:
                self.cachedict[k] = future = asyncio.Future()
                try:
                    future.set_result(await func(self, log, key))
                except Exception as e:
                    future.set_exception(e)
            return await self.cachedict[k]
        return inner
    return outer

# Kad library specific functions; these are attached to each LibObj instance
class KadProcessor:
    def __init__(self, main):
        self.main = main
        self.cachedict = {}

    def onto(self, sourcelib: LibObj): # attach to a library object
        self.sourcelib = sourcelib
        sourcelib.processor = self
        return sourcelib

    @simplecached("::lib")
    async def getLibAsync(self, log, uuid):
        #log = log(f"(lib->getLib) cache miss for element {uuid.hex()}")
        lib = SimpleNamespace(uuid=uuid)
        lib.kind = Element.Deconstruct(uuid)
        ndate, lib.name = await self.sourcelib.fetchName(lib.kind)
        if isinstance(lib.kind, ESong):
            lib.sid = "PE:Song" if await self.sourcelib.fileExists(lib.kind.fsong) else "PE:Error"
        elif isinstance(lib.kind, EList):
            lib.sid = "PE:Playlist" if await self.sourcelib.fileExists(lib.kind.n4o) else "PE:Error"
        else:
            lib.sid = "PE:Error"
            lib.name += " (unrecognised element type!)"
        lib.share = Shared(Text(lib.name, sid="PE:InClipboard" if lib.uuid in Playlist.clipboard else lib.sid))
        return lib

    @simplecached("::listdata")
    async def getListdataAsync(self, log, listuuid):
        #log = log(f"(lib->getCount) cache miss for size of playlist {listuuid.hex()}")
        lib = await self.getLibAsync(log, listuuid)

        await lib.kind.listCreateAsync(self.sourcelib, log)
        lib.sid = "PE:Playlist"
        if lib.share.body.sid != "PE:InClipboard": lib.share.body.sid = "PE:Playlist"

        meta = await self.sourcelib.readAt(lib.kind.n4o, 0, EList.BytesPerSession + EList.BytesSeparator)
        data = SimpleNamespace(
            listoffset = EList.BytesSeparator + EList.BytesPerSession*(1+BtI(meta[EList.BytesPerSession:])),
            listauth = meta[:EList.SessionCounterOffset])

        rawsize = (await self.sourcelib.getbytes(lib.kind.n4o)) - data.listoffset
        if rawsize < 0 or rawsize % EList.BytesPerRow > 0: raise Exception(f"Invalid playlist (unexpected size for playlist {listuuid.hex()})")
        data.size = rawsize // EList.BytesPerRow
        return data
    async def getCountAsync(self, log, listuuid): return (await self.getListdataAsync(log, listuuid)).size

    async def loadBoxAsync(self, log, listuuid, index, box):
        try:
            listdata = await self.getListdataAsync(log, listuuid)
            if index > listdata.size:
                raise Exception(f"error: out of bounds element for playlist {listuuid.hex()} (i{index}/{listdata.size})")
            playlist = await self.getLibAsync(log, listuuid)
            rowb = await self.sourcelib.readAt(playlist.kind.n4o,
                listdata.listoffset + (index-1)*EList.BytesPerRow, EList.BytesPerRow)
            uuid = rowb[:EList.RowAuthorOffset]
            auth = rowb[EList.RowAuthorOffset:EList.RowDateOffset]
            date = BtI(rowb[EList.RowDateOffset:])
            isOwned = "*" if auth == listdata.listauth else " "
            lib = await self.getLibAsync(log, uuid)
            box.pe.set_result(SimpleNamespace(date=date, lib=lib, rowb=rowb, auth=auth, index=index))
    
            tleft = str(index).rjust(len(str(listdata.size))) + ".  "
            tright = dateHuman(date) + f" by {isOwned}{auth.hex()} "
            box.wbase.swap(
                lib.share.fork()
                    .addFixedLeft(len(tleft), Text(tleft, "PE:Other"))
                    .addFixedRight(len(tright), Text(tright, "PE:Other")))
        except Exception as e:
            box.pe.set_exception(e)
            box.wbase.swap(Text(str(box.pe.exception()), sid="PE:Error"))
    def getBoxSync(self, log, listuuid, index):
        if index < 1: raise Exception("Element must be at least 1")
        k = str(listuuid) + "::elements"
        if k not in self.cachedict: self.cachedict[k] = {}
        if index not in self.cachedict[k]:
            #log = log(f"(lib->getBoxSync) cache miss for element {index} of playlist {listuuid.hex()}...")
            wrap = Wrapper(Playlist.Loading)
            box = SimpleNamespace(
                wbase = wrap,
                wnormal = wrap.withStyle(Playlist.STYLE_NORMAL),
                wfocused = wrap.withStyle(Playlist.STYLE_FOCUSED),
                pe = asyncio.Future())
            self.main.runAsync(self.loadBoxAsync(log, listuuid, index, box), context=log)
            self.cachedict[k][index] = box
        return self.cachedict[k][index]
    async def getPeAsync(self, log, listuuid, index):  # returns {date: Int, lib: LibElement, auth: Bytes, rowb: Bytes, index: Int} or None if not present
        return await self.getBoxSync(log, listuuid, index).pe

    def invalidate(self, log, listlib, rearrange=False):
        self.cachedict.pop(str(listlib.uuid) + "::listdata", None)
        log = log(f"(lib->invalidate) invalidated cached metadata for playlist {listlib.uuid.hex()}")
        if rearrange:
            self.cachedict.pop(str(listlib.uuid) + "::elements", None)
            log(f"rearrange required; invalidated cached elements too")
        self.main.refreshSync(log, Playlist)

    async def updateCounterTrans(self, log, listlib):  # this must be called in a transaction to make sure playlists aren't mutually modified
        log = log(f"(lib->updateCounterTrans) updating counter of playlist {listlib.uuid.hex()}")
        await self.sourcelib.clog.bump(log, listlib.uuid)
        listdata = await self.getListdataAsync(log, listlib.uuid)
        row = await self.sourcelib.readAt(listlib.kind.n4o, 0, EList.BytesPerSession)
        if row[:EList.SessionCounterOffset] != listdata.listauth: raise Exception(f"playlist auth does not match cache; refresh and try again!")
        # update counter of author
        if listdata.listauth == EList.NoneAuth:  # -> generate new (auth, counter) pair and insert it
            countb = ctime(EList.BytesCounter)
            new_auth = EList.NewAuth(log)
            await self.sourcelib.updateSync(listlib.kind.n4o, io.BytesIO(new_auth + countb), offset = 0)
            listdata.listauth = new_auth
            log(f"created fresh local session with author id {listdata.listauth.hex()}")
        else:  # -> update existing counter
            countbBase = row[EList.SessionCounterOffset:]
            # wait until updated counter is different form the current one
            while countbBase == (countb := ctime(EList.BytesCounter)): await asyncio.sleep(1)
            await self.sourcelib.updateSync(listlib.kind.n4o, io.BytesIO(countb), offset = EList.SessionCounterOffset)  # update counter
            log(f"pushed modification timestamp of author {listdata.listauth.hex()} into {BtI(countb)}")
        return listdata, countb

    async def removeElement(self, log, listlib, peList):
        log = log(f"(lib->removeElement) removing {len(peList)} element(s)")
        async with self.sourcelib.clog.batch(log):  # update element
            listdata, _ = await self.updateCounterTrans(log, listlib)
            for pe in peList:
                offset = listdata.listoffset + (pe.index-1)*EList.BytesPerRow
                rowb = await self.sourcelib.readAt(listlib.kind.n4o, offset, EList.BytesPerRow)
                if rowb != pe.rowb:
                    log(f"Element was not deleted because cache does not match persisted storage. Reload and try again.", error=True)
                    continue

                await self.sourcelib.shiftAt(listlib.kind.n4o, offset, EList.BytesPerRow)
                # clear cached playlist to force reload
                log(f"removed element at i{pe.index}")
            self.invalidate(log, listlib, rearrange=True)

    async def addToPlaylist(self, log, listlib, euuid):
        async with self.sourcelib.clog.batch(log):  # update element
            listdata, countb = await self.updateCounterTrans(log, listlib)
            byteseq = euuid + listdata.listauth + countb
            assert (len(byteseq) == EList.BytesPerRow)
            await self.sourcelib.updateSync(listlib.kind.n4o, io.BytesIO(byteseq))  # add entry to playlist file
            log(f"(lib->addToPlaylist) added element {euuid.hex()}")
            self.invalidate(log, listlib)

if len(sys.argv) < 2:
    print("No library path provided! Usage: kad [PATH TO DIRECTORY]")
else:
    StartWindow(Main(libpath=sys.argv[1]).appInit)

