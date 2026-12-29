from interface import *

HOME = ItB(Library.BytesUUID, 1)
class NoHome(Exception): pass
async def GetHome(log, lib):
    try:
        await lib.clog.push(log, HOME)
    except Clog.AlreadyExists:
        pass  # home exists already -> no problem
    except Clog.ElementNotSorted:
        raise NoHome()
    return HOME

# Common methods:
    # async synchronise(getlog, isApproved, tracked, lib1, lib2) -> performs element merge across libraries
        # Note: getlog is a function that returns a log; this is so that logs are only created if strictly necessary.

""" All elements carry a their name on a separate file:
    <uuid>.name :: ctime + name
        Stores the latest modification timestamp of the name, and the name itself.
        Note: changes to this file should trigger a clog bump.

    Important: Atomicity assumption
        All of the synchronisation and bookkeeping logic relies on an invariant;
        no two devices shall create an element simultaneously.
"""
class Element:
    @staticmethod
    def Deconstruct(uuid):  # element dispatcher
        n = BtI(uuid)
        if n & 0b1 == 0b0:  # xxxxxxx0 -> song
            return ESong(uuid)
        elif n & 0b11 == 0b01:  # xxxxxx01 -> list
            return EList(uuid)
        else:  # future-reserved
            return EUnknown(uuid)

    def __init__(self, uuid):
        self.uuid = uuid
        self.subpath = f"0x{uuid.hex()}"
        self.fname = self.subpath + '.name'
        self.subinit()

    def subinit(self): pass
    async def diagnose(self): return "no info available"
    async def synchronise(self, getlog, isApproved, tracked, lib1, lib2):
        raise Exception(f"cannot merge unknown element!")

class EUnknown(Element):
    def __getattr__(self, name):
        raise Exception(f"{name} capability unsupported for unknown elements!")

""" Songs are represented by three files:
    <uuid>.song :: song
        Raw file of the song itself
    <uuid>.lrc :: lyrics
        Raw file of the lyrics
    <uuid> :: lrc_mtime + song_mtime
        Stores the latest modification times of the song and lyrics files.
        If this file is identical, no changes need to be synced. If not, check
        lrc and song modification times independently. In each case, if there's
        conflict, survive whichever is latest.
        Note: changes to this file should trigger a clog bump. """
class ESong(Element):
    Btype = b'\x00'

    def subinit(self):
        self.flrc = self.subpath + '.lrc'
        self.fsong = self.subpath + '.song'
    async def diagnose(self):
        return "Song"

    async def deleteContents(self, lib, log):
        async with lib.clog.batch(log):
            await lib.clog.bump(log, self.uuid)
        await lib.fileClear(self.fsong)
        await lib.fileClear(self.flrc)
        await self.songCreateAsync(lib, log=log, song=ctime(), lrc=ctime())

    async def songCreateAsync(self, lib, log=None, lrc=None, song=None):  # TODO: redesign
        if await lib.fileExists(self.subpath):
            mtimes = await lib.readAt(self.subpath, 0, Library.BytesHeader*2)
            lrc_mtime, song_mtime = mtimes[:Library.BytesHeader], mtimes[Library.BytesHeader:]
        else:
            # Note: no header is the same as (NoneDate, NoneDate)
            lrc_mtime = song_mtime = Library.NoneDate
        if lrc or song:
            assert (log is not None)
            lrc_mtime = lrc or lrc_mtime
            song_mtime = song or song_mtime
            async with lib.clog.batch(log):
                await lib.clog.bump(log, self.uuid)
            await lib.updateSync(self.subpath, io.BytesIO(lrc_mtime + song_mtime), offset = 0, truncate=True)
            log(f"(songCreate) updated header of song {self.subpath}")
        return lrc_mtime, song_mtime

    async def synchronise(self, getlog, isApproved, tracked, lib1, lib2):
        # TODO: In mergeItem, only compare data once the action has been approved (just name and Song left)
        # update LRC and SONG; fetch and compare mtimes from header files if present
        lrc1, song1 = await self.songCreateAsync(lib1)
        lrc2, song2 = await self.songCreateAsync(lib2)
        lrc1_ = lrc1
        song1_ = song1
        lrc2_ = lrc2
        song2_ = song2

        lrc1i, lrc2i = BtI(lrc1), BtI(lrc2)
        song1i, song2i = BtI(song1), BtI(song2)
        if lrc1i > lrc2i:
            if isApproved("-->", "lrc update", d1 = lrc1i, d2 = lrc2i):
                lrc2_ = lrc1
                await lib2.copyFrom(getlog(), lib1, self.flrc)
        elif lrc1i < lrc2i:
            if isApproved("<--", "lrc update", d1 = lrc1i, d2 = lrc2i):
                lrc1_ = lrc2
                await lib1.copyFrom(getlog(), lib2, self.flrc)
        if song1i > song2i:
            if isApproved("-->", "song update", d1 = song1i, d2 = song2i):
                song2_ = song1
                await lib2.copyFrom(getlog(), lib1, self.fsong)
        elif song1i < song2i:
            if isApproved("<--", "song update", d1 = song1i, d2 = song2i):
                song1_ = song2
                await lib1.copyFrom(getlog(), lib2, self.fsong)
        if lrc1_ != lrc1 or song1_ != song1:  # lib1 modified
            await lib1.updateSync(self.subpath, io.BytesIO(lrc1_ + song1_), offset = 0, truncate=True)
            tracked.modified1 = True
        if lrc2_ != lrc2 or song2_ != song2:  # lib2 modified
            await lib2.updateSync(self.subpath, io.BytesIO(lrc2_ + song2_), offset = 0, truncate=True)
            tracked.modified2 = True

""" Lists are represented by one file [n4o]:
<uuid>.n4o ::
    (local auth, last modification time, number of foreign sessions)
        # local auth is the author id of this replica; may be NoneAuth if it hasn't modified the playlist
    [(auth, last modification time)...]
        # foreign sessions (local replica's excluded)
    [(auth, addition time, element)]
        # elements of the list itself"""
class EList(Element):
    Btype = b'\x01'

    BytesAuth = 4
    BytesCounter = Library.BytesHeader  # TODO: add more precision bytes to allow more than 1 element per second (at least one byte; 256 elements per second)
    BytesSeparator = Library.BytesHeader  # counts the amount of foreign sessions

    NoneAuth = ItB(BytesAuth, 0)

    # Session structure: (auth, counter)
    SessionCounterOffset = BytesAuth
    BytesPerSession = SessionCounterOffset + BytesCounter

    # Row structure: (element, auth, date)
    RowAuthorOffset = Library.BytesUUID
    RowDateOffset = RowAuthorOffset + BytesAuth
    BytesPerRow = RowDateOffset + BytesCounter

    @staticmethod
    def NewAuth(log):  # create new auth identifier
        auth = ctime()
        assert (len(auth) == EList.BytesAuth)
        return auth

    def subinit(self):
        self.n4o = self.subpath + '.n4o'
    async def diagnose(self):
        return "Playlist"

    async def deleteContents(self, lib, log):
        async with lib.clog.batch(log):
            await lib.clog.bump(log, self.uuid)
        await lib.fileClear(self.n4o)

    async def migrateFrom_nao(self, lib, log):
        """ Lists are represented by one file [nao]:
        <uuid>.nao ::
            [(auth, last modification time)...]
            (local auth, null counter)
                # the null counter signals that this row is the special separator
                # local auth is the author id of this replica; may be NoneAuth if it hasn't modified the playlist
            [(auth, addition time, element)]
                # elements of the list itself"""

        hook = Hook()
        task = asyncio.create_task(
            lib.updatestream(self.subpath + '.n4o', hook.reader, offset = 0, truncate=True))
        try:
            nullCounter = EList.BytesCounter * b'\x00'
            async with lib.readstream(self.subpath + '.nao') as naoReader:
                auths = []
                sessions = []
                owner = None
                while True:
                    auth = await naoReader(EList.BytesAuth)
                    counter = await naoReader(EList.BytesCounter)
                    if counter == nullCounter:
                        owner = auth
                        break
                    auths.append(auth)
                    sessions.append(auth + counter)
                
                if owner != EList.NoneAuth and owner in auths:
                    meta = sessions.pop(auths.index(owner))
                else:
                    meta = EList.NoneAuth + ItB(EList.BytesCounter, 0)
                hook.feed(meta)
                hook.feed(ItB(EList.BytesSeparator, len(sessions)))
                for r in sessions: hook.feed(r)
                while (chunk := await naoReader(LibObj.CHUNKSIZE)): hook.feed(chunk)
            hook.done()
        except Exception as e:
            hook.fail(e)
        finally:
            await task
        await lib.fileClear(self.subpath + '.nao')
        log(f"playlist {self.subpath} of .nao format (deprecated since 10/10/2026) migrated into .n4o format", error=True)

    async def migrateFrom_list(self, lib, log):
        """ Lists are represented by two files [list]:
        <uuid>.list :: auth + [(auth, addition time, element)]
            Stores the auth of the device where this copy is stored (this changes
            from copy to copy),
            Then, all the elements of the list, indicating which device added it, when,
            and the element itself.
            Must always contain the auth (cannot be empty)
            Note: adding or removing an element in the playlist should update the auth counter.
        <uuid> :: [(auth, ctime)]
            Stores each author that modified the playlist, and its latest modification counter.
            Might be empty (and thus not exist) if the list has not been modified yet
            Note: changes to this file should trigger a clog bump."""
        hook = Hook()
        task = asyncio.create_task(
            lib.updatestream(self.subpath + '.nao', hook.reader, offset = 0, truncate=True))
        try:
            nullCounter = EList.BytesCounter * b'\x00'
            async with lib.readstream(self.subpath) as syncReader:
                while (row := await syncReader(EList.BytesPerSession)):
                    if row[EList.SessionCounterOffset:] == nullCounter:
                        raise Exception("cannot migrate legacy .list playlist (zero-counter found)!")
                    hook.feed(row)
            async with lib.readstream(self.subpath + '.list') as listReader:
                hook.feed(await listReader(EList.BytesAuth))  # add local auth
                hook.feed(nullCounter)  # add null counter
                while (chunk := await listReader(LibObj.CHUNKSIZE)): hook.feed(chunk)
            hook.done()
        except Exception as e:
            hook.fail(e)
        finally:
            await task
        await lib.fileClear(self.subpath)
        await lib.fileClear(self.subpath + '.list')
        log(f"playlist {self.subpath} of .list format (deprecated since 02/10/2026) migrated into .nao format", error=True)

    async def listCreateAsync(self, lib, log):  # called before doing stuff on a playlist; makes sure the file is properly initialised
        if not await lib.fileExists(self.n4o):
            if await lib.fileExists(self.subpath + '.list'):  # legacy .list model -> migrate data
                await self.migrateFrom_list(lib, log)
            if await lib.fileExists(self.subpath + '.nao'):
                await self.migrateFrom_nao(lib, log)

        if not await lib.fileExists(self.n4o):
            # if .n4o file doesn't exist, create a base one
            log = log(f"(listCreate) creating new file {self.n4o}")
            # empty self-session + seprator (0 foreign sessions)
            contents = EList.NoneAuth + ItB(EList.BytesCounter, 0) + ItB(EList.BytesSeparator, 0)
            await lib.updateSync(self.n4o, io.BytesIO(contents), offset = 0, truncate=True)

    class AlreadySynced(Exception): pass
    async def synchronise(self, getlog, isApproved, tracked, lib1, lib2):
        if isApproved("<->", "playlist merge"):
            try:
                tracked.modified1, tracked.modified2 = await self.merge(getlog(), lib1, lib2)
            except EList.AlreadySynced:
                getlog()(f"playlists already match; nothing was merged", error=True)

    async def merge(self, log, lib1, lib2):
        """ Note for maintainers:
        This code implements an asymmetrical sorted merge which is a pain to think about.
        The idea is to run a normal sortedmerge but with a carry/accumulator (changes.pending)
        per replica. After selecting a winner, compare the winner with the accumulated value,
        if the accumulator wins, write that instead and then accumulate the original winner.
        Little soundness proof:
            The accumulator is always compared if it exists in the other library, because it can
            only be added when either the library has no more sessions (meaning it's bigger than
            all of them), or when it is smaller than the chosen winner; now since the winner is
            always the smallest value of both libraries, its match, if it existed, should've been
            found earlier, which means it does not exist.
        """
        await self.listCreateAsync(lib1, log)  # intialise lib1 list
        await self.listCreateAsync(lib2, log)  # intialise lib2 list
        authdict1 = {}
        authdict2 = {}
        changes = SimpleNamespace(mergephase=0)
        async def handler(p1, p2):
            if changes.mergephase < 2:  # still merging sessions
                auth1 = p1.row[:EList.SessionCounterOffset]
                auth2 = p2.row[:EList.SessionCounterOffset]
                if changes.mergephase < 1:  # first row (self-session) -> keep rows as-is in each replica
                    changes.mergephase = 1

                    changes.remaining1 = BtI(p1.row[EList.BytesPerSession:])
                    log1 = log(f"{changes.remaining1} foreign sessions on [{lib1.displayName}]")
                    if auth1 != EList.NoneAuth:  # lib1 has a session -> add it
                        authdict1[auth1] = BtI(p1.row[EList.SessionCounterOffset:EList.BytesPerSession])
                        changes.pending2 = p1.row[:EList.BytesPerSession]
                        log1(f"-> found self-session <{auth1.hex()}: {authdict1[auth1]}>")
                    else:
                        changes.pending2 = b''

                    changes.remaining2 = BtI(p2.row[EList.BytesPerSession:])
                    log2 = log(f"{changes.remaining2} foreign sessions on [{lib2.displayName}]")
                    if auth2 != EList.NoneAuth:  # lib2 has a session -> add it
                        authdict2[auth2] = BtI(p2.row[EList.SessionCounterOffset:EList.BytesPerSession])
                        changes.pending1 = p2.row[:EList.BytesPerSession]
                        log2(f"-> found self-session <{auth2.hex()}: {authdict2[auth2]}>")
                    else:
                        changes.pending1 = b''
                    p1.advance = p2.advance = True
                    p1.rowsize = p2.rowsize = EList.BytesPerSession  # set rowsize for sessions merge
                    changes.logSessions = log(f"collecting sessions...")
                    changes.own1 = auth1
                    changes.own2 = auth2
                    changes.modified1 = False
                    changes.modified2 = False
                    changes.final1 = changes.final2 = 0
                    p1.write = p1.row
                    p2.write = p2.row

                else:
                    unionAuth = None
                    if changes.remaining1 > 0 and not (changes.remaining2 > 0 and BtI(auth2) < BtI(auth1)):
                        if auth1 == changes.own1: raise Exception(f"[{lib1.displayName}] lists its own session as foreign!")
                        authdict1[auth1] = BtI(p1.row[EList.SessionCounterOffset:])
                        p1.advance = True
                        unionAuth = auth1
                    if changes.remaining2 > 0 and not (changes.remaining1 > 0 and BtI(auth1) < BtI(auth2)):
                        if auth2 == changes.own2: raise Exception(f"[{lib2.displayName}] lists its own session as foreign!")
                        authdict2[auth2] = BtI(p2.row[EList.SessionCounterOffset:])
                        p2.advance = True
                        unionAuth = auth2
                    assert unionAuth  # at least one <if> must be entered (possibly both)

                    if len(authdict1) > 512 or len(authdict2) > 512: raise Exception("Playlist has too many sessions; merge aborted")
                    unionCounter = max(authdict1.get(unionAuth, -1), authdict2.get(unionAuth, -1))
                    unionRow = unionAuth + ItB(EList.BytesCounter, unionCounter)
                    added = changes.logSessions(f"adding foreign session <{unionAuth.hex()}: {unionCounter}>")
                    if p1.advance:
                        changes.remaining1 -= 1
                        added(f"-> found with counter {authdict1[auth1]} on [{lib1.displayName}] ({changes.remaining1} sessions left)")
                    if p2.advance:
                        changes.remaining2 -= 1
                        added(f"-> found with counter {authdict2[auth2]} on [{lib2.displayName}] ({changes.remaining2} sessions left)")

                    if unionAuth == changes.own1:  # self-session -> do not write!
                        added(f"  (skipped on [{lib1.displayName}]; it's a self-session)")
                        if authdict1.get(unionAuth, -1) != unionCounter:
                            raise Exception(f"[{lib1.displayName}] self-session's ({changes.own1.hex()}) is non-authoritative!")
                    else:
                        changes.final1 += 1
                        p1.write = unionRow
                        if changes.pending1 and BtI(changes.pending1[:EList.SessionCounterOffset]) == BtI(unionAuth):  # pending matches -> compare counters
                            added(f"  (discarded pending session of [{lib1.displayName}])")
                            assert (BtI(changes.pending1[EList.SessionCounterOffset:]) <= unionCounter)  # if we've seen pending1 we should've considered it for unionCounter!
                            changes.pending1 = None  # session already chosen -> pending is redundant
                        elif changes.pending1 and BtI(changes.pending1[:EList.SessionCounterOffset]) < BtI(unionAuth):  # pending comes first -> swap pending and union
                            added(f"  (swapped with pending session {changes.pending1[:EList.SessionCounterOffset].hex()} on [{lib1.displayName}])")
                            p1.write, changes.pending1 = changes.pending1, p1.write
                        if p1.write != p1.row: changes.modified1 = True  # if writing, check if it got modified

                    if unionAuth == changes.own2:  # self-session -> do not write!
                        added(f"  (skipped on [{lib2.displayName}]; it's a self-session)")
                        if authdict2.get(unionAuth, -1) != unionCounter:
                            raise Exception(f"[{lib2.displayName}] self-session's ({changes.own2.hex()}) is non-authoritative!")
                    else:
                        changes.final2 += 1
                        p2.write = unionRow
                        if changes.pending2 and BtI(changes.pending2[:EList.SessionCounterOffset]) == BtI(unionAuth):  # pending matches -> compare counters
                            added(f"  (discarded pending session of [{lib2.displayName}])")
                            assert (BtI(changes.pending2[EList.SessionCounterOffset:]) <= unionCounter)  # if we've seen pending2 we should've considered it for unionCounter!
                            changes.pending2 = None  # session already chosen -> pending is redundant
                        elif changes.pending2 and BtI(changes.pending2[:EList.SessionCounterOffset]) < BtI(unionAuth):  # pending comes first -> swap pending and union
                            added(f"  (swapped with pending session {changes.pending2[:EList.SessionCounterOffset].hex()} on [{lib2.displayName}])")
                            p2.write, changes.pending2 = changes.pending2, p2.write
                        if p2.write != p2.row: changes.modified2 = True  # if writing, check if it got modified


                # if a library is exhausted, don't advance it!
                if changes.remaining1 == 0: p1.advance = False
                if changes.remaining2 == 0: p2.advance = False
                # both libraries exhausted -> move to list
                if changes.remaining1 == 0 and changes.remaining2 == 0:
                    if changes.pending1:
                        changes.logSessions(f"adding pending session of {changes.pending1[:EList.SessionCounterOffset].hex()} to [{lib1.displayName}]")
                        changes.final1 += 1
                        p1.write += changes.pending1
                        changes.modified1 = True
                    if changes.pending2:
                        changes.logSessions(f"adding pending session of {changes.pending2[:EList.SessionCounterOffset].hex()} to [{lib2.displayName}]")
                        changes.final2 += 1
                        p2.write += changes.pending2
                        changes.modified2 = True

                    # write respective separators
                    authdictStr = ''.join(
                        f"\n  <{auth.hex()}: " +
                        f"{'*' if auth == changes.own1 else ' '}{authdict1.get(auth, -1)}, " +
                        f"{'*' if auth == changes.own2 else ' '}{authdict2.get(auth, -1)}>" +
                        (' (needs merging)' if authdict1.get(auth, -1) != authdict2.get(auth, -1) else '')
                        for auth in authdict1.keys() | authdict2.keys())
                    log(f"sessions [{lib1.displayName} ({changes.final1}), {lib2.displayName} ({changes.final2})] before merging are: {authdictStr}")
                    if not (changes.modified1 or changes.modified2): raise EList.AlreadySynced()  # nothing to merge!
                    # prepare list merge
                    p1.advance = p2.advance = True
                    p1.rowsize = p2.rowsize = EList.BytesPerRow  # set rowsize for list merge
                    changes.logList = log(f"merging playlist elements...")
                    changes.mergephase = 2
                    changes.discovered = 0
                    changes.deleted = 0

            else:  # now merging list elements
                cmp1 = p1.row[EList.RowAuthorOffset:]
                cmp2 = p2.row[EList.RowAuthorOffset:]
                if p1.row == p2.row:  # elements match (no conflict) -> copy and continue
                    p1.advance = p2.advance = True
                    p1.write = p2.write = p1.row
                elif (not p1.row) or (p2.row and BtI(cmp2) < BtI(cmp1)):
                    # lib2 has an element that lib1 does not
                    p2.advance = True
                    date = BtI(p2.row[EList.RowDateOffset:])
                    uuid = p2.row[:EList.RowAuthorOffset]
                    auth = p2.row[EList.RowAuthorOffset:EList.RowDateOffset]
                    prefix = f"Found [{lib2.displayName}] only: {uuid.hex()}, {dateHuman(date)} by {auth.hex()}"
                    if (auth not in authdict2) or date > authdict2[auth]:
                        changes.logList(f"{prefix} -> error: row not known by owner", error=True)
                        raise Exception(f"[{lib2.displayName}] source is corrupted")
                    if (auth not in authdict1) or date > authdict1[auth]:
                        p1.write = p2.write = p2.row
                        changes.discovered += 1
                        changes.logList(f"{prefix} -> unknown (#)")
                    else:
                        changes.deleted += 1
                        changes.logList(f"{prefix} -> deleted (-)")
                elif (not p2.row) or (p1.row and BtI(cmp1) < BtI(cmp2)):
                    # lib1 has an element that lib2 does not
                    p1.advance = True
                    date = BtI(p1.row[EList.RowDateOffset:])
                    uuid = p1.row[:EList.RowAuthorOffset]
                    auth = p1.row[EList.RowAuthorOffset:EList.RowDateOffset]
                    prefix = f"Found [{lib1.displayName}] only: {uuid.hex()}, {dateHuman(date)} by {auth.hex()}"
                    if (auth not in authdict1) or date > authdict1[auth]:
                        changes.logList(f"{prefix} -> error: row not known by owner!", error=True)
                        raise Exception(f"[{lib1.displayName}] source is corrupted")
                    if (auth not in authdict2) or date > authdict2[auth]:
                        p1.write = p2.write = p1.row
                        changes.discovered += 1
                        changes.logList(f"{prefix} -> unknown (#)")
                    else:
                        changes.deleted += 1
                        changes.logList(f"{prefix} -> deleted (-)")
                else:
                    changes.logList(f"error: found uncomparable rows (mismatched UUIDs on the same operation)!", error=True)
                    raise Exception("playlist merge is ambiguous")
        await sortedmerge(self.n4o, lib1, lib2, EList.BytesPerSession + EList.BytesSeparator, handler)  # merge nao files
        if changes.mergephase < 2: raise Exception(f"playlist corrupted (no metadata)!")
        # TODO: can these updates be done in the same sortedmerge? (to prevent broken half-states)
        await lib1.updateSync(self.n4o, io.BytesIO(ItB(EList.BytesSeparator, changes.final1)), offset = EList.BytesPerSession)
        await lib2.updateSync(self.n4o, io.BytesIO(ItB(EList.BytesSeparator, changes.final2)), offset = EList.BytesPerSession)
        log(f"lists merged! {changes.deleted} rows deleted and {changes.discovered} rows discovered")
        return changes.modified1, changes.modified2

""" Explanation of merge algorithm:
The reason for 'pending' is that, in a normal sortedmerge, every row in the sorted output appeared in one of the two inputs (maybe both). But in this case, it is possible for a row in the output to not come from either input. Why?
Suppose replica A it itself an author, and thus contains a session <a: ...>. Then replica B has never seen it. The sorted merge of their foreign sessions never sees <a: ...>, because A does not list it as foreign and B never saw it. But B should learn about it. To account for this discrepancy, B's accumulator (pending) starts containing <a: ...> from the beginning (when A's session is put into B's pending and vice versa).
This guarantees that A's session, even if not listed in A's foreigners, will still be inserted into B, and vice versa.
But now because each step of the sortedmerge produces one row only, this shifts every produced output. Suppose that, building over the earlier example, A and B list a bunch of other foreign sessions. One of them, call it <x: ...> sorts before <a: ...>. When this row is found, and chosen to be added, we can't add it to B; because its pending session <a: ...> should be added first. This is when we 'swap' the accumulator and the chosen row; we add <a: ...> and set pending=<x: ...>.
Now the problem repeats, but now <x: ...> is the row B must learn about eventually.
If the next chosen row sorts before <x: ...>, the swap occurs again, carrying each session over. On the other hand, if the chosen row sorts after the pending row, the pending row remains pending and the chosen is added normally.
In the end, if a pending row remains pending, it is simply appended as another foreign session.
A special case occurs if the pending row is at some point chosen. This can happen, for example, if B already listed A's session <a: ...> as a foreign session. When that row is chosen, because it's the same as the pending, "both" get added at once (the session is added, and the pending is discarded).
"""


