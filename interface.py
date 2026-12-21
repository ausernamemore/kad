from tengine import *
from contextlib import asynccontextmanager
from types import SimpleNamespace
from datetime import datetime
import os
import io
import traceback
import tempfile
import hashlib
import time
import secrets

"""
    This file describes an abstraction over the file system,
    known as the interface, that the Kad client relies on
"""

DATEFORMAT = '%H:%M, %d/%m/%Y'
DATEFORMATALT = '%d/%m/%Y'  # date only format alternative
HASHEMPTY = hashlib.md5().digest()
HASHSIZE = len(HASHEMPTY)

def BtI(b):
    if len(b) == 0: raise Exception("Can't turn empty string into a number")
    return int.from_bytes(b, 'little', signed=False)
def ItB(size, i):
    return i.to_bytes(size, 'little')
def ctime(size=None):
    if size is None: size = Library.BytesHeader
    if size < 4: raise Exception("Timestamps must be at least 4 bytes!")
    return ItB(size, int(time.time()))
def dateHuman(date):
    if date == 0: return "none"
    return datetime.fromtimestamp(date).strftime(DATEFORMAT)
def periodHuman(period):
    days = period // (60*60*24)
    period = period % (60*60*24)
    hours = period // (60*60)
    period = period % (60*60)
    minutes = period // 60
    period = period % 60
    return (
        (f"{days} days " if days > 0 else "") +
        (f"{hours} hours " if hours > 0 else "") +
        (f"{minutes} minutes " if minutes > 0 else "") +
        (f"{period} seconds " if period > 0 else "")) or "zero"
def reprMilis(elapsed):  # input must be in miliseconds
    elapsed = int(elapsed / 1000)
    seconds = elapsed % 60
    minutes = ((elapsed - seconds) // 60)
    return f"{minutes}:{seconds:02}"

class Hook:
    class StreamCompleted(Exception): pass
    class FeedOnCompleted(Exception): pass
    def __init__(self):
        self.buf = bytearray()
        self.exc = None
        self.evt = asyncio.Event()
    def fail(self, exc):
        if self.exc is not None:
            return
        self.exc = exc
        self.evt.set()
    def feed(self, data):
        if self.exc is not None:
            if isinstance(self.exc, Hook.StreamCompleted): raise Hook.FeedOnCompleted()
            return # other exceptions ignored: they'll be raised by the reader anyway
        self.buf.extend(data)
        self.evt.set()
    async def reader(self, n):
        while (self.exc is None) and (n > len(self.buf)):
            self.evt.clear()
            await self.evt.wait()  # wait for an update before running loop again
        if self.exc is not None:
            try:
                raise self.exc
            except Hook.StreamCompleted:
                pass  # stream completed (EOF) -> all good, output buffer as-is
        # return data once enough data or EOF is reached
        n = min(n, len(self.buf))
        s = bytes(self.buf[:n])
        del self.buf[:n]
        return s
    def done(self): self.fail(Hook.StreamCompleted())  # send EOF signal

async def sortedmerge(subpath, lib1, lib2, rowsize, async_handler, offset = 0):
    hook1 = Hook()
    hook2 = Hook()
    tasks = asyncio.gather(
        asyncio.create_task(lib1.updatestream(subpath, hook1.reader, offset = offset, truncate=True)),
        asyncio.create_task(lib2.updatestream(subpath, hook2.reader, offset = offset, truncate=True)))
    try:  # sorted merge
        async with lib1.readstream(subpath) as reader1, lib2.readstream(subpath) as reader2:
            if offset > 0:
                await reader1(offset)
                await reader2(offset)
            p1 = SimpleNamespace(advance = True, rowsize = rowsize)
            p2 = SimpleNamespace(advance = True, rowsize = rowsize)
            while True:
                if p1.advance:
                    p1.row = await reader1(p1.rowsize)
                    if p1.row and len(p1.row) != p1.rowsize: Exception(f"[sortedmerge] not enough bytes for expected rowsize!")
                if p2.advance:
                    p2.row = await reader2(p2.rowsize)
                    if p2.row and len(p2.row) != p2.rowsize: Exception(f"[sortedmerge] not enough bytes for expected rowsize!")
                if not (p1.row or p2.row): break  # nothing left to read -> stop
                p1.advance = p2.advance = False  # set advance flags to default (False)
                p1.write = p2.write = b''  # set write data back to default (None)
                await async_handler(p1, p2)
                if p1.write: hook1.feed(p1.write)
                if p2.write: hook2.feed(p2.write)
        hook1.done()
        hook2.done()
    except Exception as e:
        hook1.fail(e)
        hook2.fail(e)
    finally:
        await tasks  # wait for writer to finish or propagate an exception

class Library:
    BytesHeader = 4  # Todo: use 8 bytes instead to mitigate Y2038 problem
    BytesUUID = 1 + BytesHeader
    BytesName = 512
    NoneDate = ItB(BytesHeader, 0)

class Clog:  # Fenwick tree storing XOR aggregates of entries to efficiently detect changes
    BytesNonce = 8
    BytesToken = 16

    # Row structure: (uuid, nonce, token)
    NonceOffset = Library.BytesUUID
    TokenOffset = NonceOffset + BytesNonce
    BytesPerRow = TokenOffset + BytesToken

    @staticmethod
    def randomToken():  # returns random integer (with size=Clog.BytesToken)
        return BtI(secrets.token_bytes(Clog.BytesToken))

    @staticmethod
    def computeNonce(row):  # compute a row's nonce as the hash of the previous uuid+nonce pair
        md5 = hashlib.md5()
        if row is not None:
            assert (len(row) == Library.BytesUUID + Clog.BytesNonce)
            md5.update(row)
        nonce = md5.digest()[:Clog.BytesNonce]  # run digest and take only first bytes
        assert (len(nonce) == Clog.BytesNonce)
        return nonce

    class Transaction: pass
    class BumpT(Transaction):
        def __init__(self, lock):
            self.lock = lock  # lock to prevent simulateneous bumps
            self.pendingRows = None
            self.cachedValues = {}
            self.dirtyValues = set()

    def __init__(self, libobj):
        self.libobj = libobj
        self.trans = None
        self.tlock = asyncio.Lock()
    class ForbiddenAction(Exception): pass
    def protected(self):
        if self.trans is None:
            raise Clog.ForbiddenAction()
    class TransactionActive(Exception): pass
    @asynccontextmanager
    async def transaction(self, newtrans=None, nowait=False):
        if nowait and self.tlock.locked(): raise Clog.TransactionActive()  # transaction already running!
        await self.tlock.acquire()
        assert (self.trans is None)
        self.trans = newtrans or Clog.Transaction()
        assert isinstance(self.trans, Clog.Transaction)
        try:
            yield self.trans
        finally:  # release transaction
            self.trans = None
            self.tlock.release()

    async def getRows(self):
        self.protected()
        return (await self.libobj.getbytes('clog'))//Clog.BytesPerRow 

    class ElementNotFound(Exception): pass
    async def getPos(self, uuid):  # returns the fenwick_index of a given uuid
        self.protected()
        assert (len(uuid) == Library.BytesUUID)
        offset = await self.libobj.binarysearch('clog', baseOffset=0, rowsize=Clog.BytesPerRow, target=uuid)
        if offset is None: raise Clog.ElementNotFound()
        return offset//Clog.BytesPerRow + 1

    async def getAggregated(self, fenwick_index):
        self.protected()
        if isinstance(self.trans, Clog.BumpT) and fenwick_index in self.trans.cachedValues:
            return self.trans.cachedValues[fenwick_index][1]  # aggregated token already cached -> use cached
        pos = Clog.BytesPerRow*(fenwick_index-1)
        row = await self.libobj.readAt('clog', pos, Clog.BytesPerRow)
        aggregated = BtI(row[Clog.TokenOffset:])
        if isinstance(self.trans, Clog.BumpT):
            self.trans.cachedValues[fenwick_index] = [row[:Clog.TokenOffset], aggregated]  # cache aggregated value
        return aggregated

    async def getToken(self, fenwick_index):  # returns the individual token of a given fenwick_index
        self.protected()
        subtracted = 0
        step = fenwick_index & (-fenwick_index)
        while True:  # collect and aggregate token and its children
            step = step>>1
            subtracted ^= await self.getAggregated(fenwick_index - step)
            if step == 0: break  # note: break AFTER xoring aggregated token itself (when step == 0).
        return subtracted

    class AlreadyExists(Exception): pass
    class ElementNotSorted(Exception): pass
    async def push(self, log, uuid):  # adds a new uuid into the clog if possible
        async with self.transaction():
            try:
                await self.getPos(uuid)
            except Clog.ElementNotFound:  # element not taken -> all good
                size = Clog.BytesPerRow * await self.getRows()
                if size > 0:  # make sure top uuid is smaller than new one so they remain sorted
                    row = await self.libobj.readAt('clog', size - Clog.BytesPerRow, Clog.BytesPerRow)
                    if BtI(row[:Clog.NonceOffset]) > BtI(uuid): raise Clog.ElementNotSorted()
                    prev = row[:Clog.TokenOffset]
                else:
                    prev = None
                aggregated = Clog.randomToken()
                newrow = uuid + Clog.computeNonce(prev) + aggregated.to_bytes(Clog.BytesToken, 'little')
                assert (len(newrow) == Clog.BytesPerRow)
                await self.libobj.updateSync('clog', io.BytesIO(newrow))
                log(f"(clog->new) added new clog entry")
            else:  # uuid taken -> error
                raise Clog.AlreadyExists()

    @asynccontextmanager
    async def batch(self, log):
        lock = asyncio.Lock()
        await lock.acquire()  # get lock before the transaction to make sure no bumps occur until ready
        async with self.transaction(Clog.BumpT(lock)) as transBatch:
            transBatch.pendingRows = await self.getRows()
            lock.release()  # release lock to allow bumps
            yield
            self.trans = Clog.Transaction()  # change transaction to prevent further bumps while flushing
            if lock.locked(): raise Exception("No bumps should be active after transaction; await before comitting!")
            if transBatch.pendingRows != await self.getRows(): raise Exception("Clog changed while flushing!")
            # transaction completed with no errors -> flush changes
            fenwick_next = 0
            run_rows = []
            logFlush = log(f"(clog->batch) flushing bumps")
            async def flushRun():
                if len(run_rows) == 0: return  # nothing to flush
                fenwick_start = fenwick_next - len(run_rows)
                pos = Clog.BytesPerRow*(fenwick_start-1)
                await self.libobj.updateSync('clog', io.BytesIO(b''.join(run_rows)), offset = pos)
                run_rows.clear()
                logFlush(f"modified slice {fenwick_start}:{fenwick_next} ({fenwick_next-fenwick_start} rows)")

            for fenwick_index in sorted(transBatch.dirtyValues):
                row_aggregated = transBatch.cachedValues[fenwick_index]
                if fenwick_index == fenwick_next and (Clog.BytesPerRow*len(run_rows)) < LibObj.CHUNKSIZE:  # continue run
                    fenwick_next += 1
                else:  # flush run and start new one
                    await flushRun()
                    fenwick_next = fenwick_index + 1
                run_rows.append(row_aggregated[0] + row_aggregated[1].to_bytes(Clog.BytesToken, 'little'))
            await flushRun()

    async def bump(self, log, uuid, token = None):  # update an entry's token in a library's changelog
        if not isinstance(self.trans, Clog.BumpT): raise Exception("Should not use bump outside a batch transaction!")
        async with self.trans.lock:
            log = log(f"(clog->bump) bumping element {uuid.hex()} on library {self.libobj.displayName}")
            fenwick_index = await self.getPos(uuid)
            if token is None:  # new token is meant to be random -> no need to fetch old
                delta = Clog.randomToken()
            else:  # expensive but necessary if a specific new token is given
                delta = token ^ await self.getToken(fenwick_index)

            while True:
                if fenwick_index > self.trans.pendingRows: break
                old = await self.getAggregated(fenwick_index)
                self.trans.cachedValues[fenwick_index][1] = old ^ delta
                self.trans.dirtyValues.add(fenwick_index)
                fenwick_index += fenwick_index & (-fenwick_index)

    @staticmethod
    async def _align(log, lib1, lib2):  # aligns clog files and returns total number of rows
        """ Note: when importing new elements, we use '0' as the individual token because, assuming the likelyhood of a
            random token being 0 is neligibile, we can guarantee freshly imported elements in different devices are in
            fact identical because they both have no data at all. Advantages:
                - Using a common identity means two devices who just imported an element already agree
                    (thus, no false-positive when diffing afterwards)
                - 0 is the neutral element of max(), so excluding elements on a freshly aligned library won't modify
                    the original library's versions """
        log = log(f"(clog->align) aligning changelogs")
        lo = 0
        rows1 = await lib1.clog.getRows()
        rows2 = await lib2.clog.getRows()
        hi = min(rows1, rows2)
        while lo != hi:
            mid = (lo + hi) // 2
            pos = Clog.BytesPerRow*mid
            n1 = await lib1.readAt('clog', pos, Library.BytesUUID + Clog.BytesNonce)
            n2 = await lib2.readAt('clog', pos, Library.BytesUUID + Clog.BytesNonce)
            if n1 == n2: lo = mid + 1  # equal -> LCE must be bigger
            else: hi = mid  # not equal -> LCE might be this one, or smaller
        lce = lo  # or hi, since both are equal
        log(f"found {lce} rows already aligned")
        rowsTotal = rows1 + rows2 - lce  # (inclusion-exclusion principle)
        if lce == max(rows1, rows2):  # no changes -> skip replace
            log(f"already aligned; merge skipped")
            return rowsTotal

        tophash = None
        source1 = SimpleNamespace(orphaned={}, index=lce+1)
        sink1 = SimpleNamespace(orphaned={}, index=lce+1)
        source2 = SimpleNamespace(orphaned={}, index=lce+1)
        sink2 = SimpleNamespace(orphaned={}, index=lce+1)
        fenwick_index = lce
        while fenwick_index > 0:  # collect orphaned nodes from the aligned region; O(log n)
            pos = Clog.BytesPerRow*(fenwick_index-1)
            row1 = await lib1.readAt('clog', pos, Clog.BytesPerRow)
            row2 = await lib2.readAt('clog', pos, Clog.BytesPerRow)
            if tophash is None: tophash = row1[:Clog.TokenOffset]
            if row1[:Clog.TokenOffset] != row2[:Clog.TokenOffset]:
                log(f"Found misaligned clog rows at fenwick index {fenwick_index} (byte at {pos})"
                    + f"\nrow1: {row1.hex()}"
                    + f"\nrow2: {row2.hex()}", error=True)
                raise Exception(f"[align] fatal error: misaligned clogs!")
            step = fenwick_index & (-fenwick_index)
            parent = fenwick_index + step
            source1.orphaned[parent] = sink1.orphaned[parent] = BtI(row1[Clog.TokenOffset:])
            source2.orphaned[parent] = sink2.orphaned[parent] = BtI(row2[Clog.TokenOffset:])
            fenwick_index -= step  # move to next newest orphaned

        logMerge = log(f"performing sorted merge")
        def update(dic, aggregated):
            parent = dic.index + (dic.index & (-dic.index))
            dic.orphaned[parent] = dic.orphaned.get(parent, 0) ^ aggregated
            dic.index += 1
        async def handler(p1, p2):
            nonlocal tophash
            nonce = Clog.computeNonce(tophash)
            uuid1 = p1.row[:Clog.NonceOffset]
            uuid2 = p2.row[:Clog.NonceOffset]

            if uuid1 and ((not uuid2) or BtI(uuid1) <= BtI(uuid2)):
                p1.advance = True
                aggregated = BtI(p1.row[Clog.TokenOffset:])
                individual = source1.orphaned.pop(source1.index, 0) ^ aggregated  # subtract our included children
                p1.write = p1.row[:Clog.NonceOffset]
                logMerge(f"(clog->align) (->{sink1.index}) found element {uuid1.hex()} from lib1 with token {hex(individual)} at {source1.index}")
                update(source1, aggregated)  # include ourselves in our parent
            else:
                # we don't touch source1 at all because this element comes from library 2!
                individual = 0
                p1.write = p2.row[:Clog.NonceOffset]
            aggregated = sink1.orphaned.pop(sink1.index, 0) ^ individual
            p1.write += nonce + aggregated.to_bytes(Clog.BytesToken, 'little')
            update(sink1, aggregated)  # include ourselves in our parent

            if uuid2 and ((not uuid1) or BtI(uuid2) <= BtI(uuid1)):
                p2.advance = True
                aggregated = BtI(p2.row[Clog.TokenOffset:])
                individual = source2.orphaned.pop(source2.index, 0) ^ aggregated  # subtract our included children
                p2.write = p2.row[:Clog.NonceOffset]
                logMerge(f"(clog->align) (->{sink2.index}) found element {uuid2.hex()} from lib2 with token {hex(individual)} at {source2.index}")
                update(source2, aggregated)  # include ourselves in our parent
            else:
                # we don't touch source2 at all because this element comes from library 1!
                individual = 0
                p2.write = p1.row[:Clog.NonceOffset]
            aggregated = sink2.orphaned.pop(sink2.index, 0) ^ individual
            p2.write += nonce + aggregated.to_bytes(Clog.BytesToken, 'little')
            update(sink2, aggregated)  # include ourselves in our parent

            assert (p1.write[:Clog.TokenOffset] == p2.write[:Clog.TokenOffset])
            tophash = p1.write[:Clog.TokenOffset]

        await sortedmerge('clog', lib1, lib2, Clog.BytesPerRow, handler, offset = Clog.BytesPerRow*lce)
        log(f"alignment completed! {rowsTotal} rows included")
        return rowsTotal

    @staticmethod
    async def fastdiff(log, lib1, lib2):
        log = log(f"(clog->diff) computing fast diff...")
        differing = set()
        async with lib1.clog.transaction(), lib2.clog.transaction():
            fenwick_index = await Clog._align(log, lib1, lib2)  # fenwick_index is both the number of rows and the one-based index of the latest row
            if (chunkedRows := LibObj.CHUNKSIZE // Clog.BytesPerRow) < 1: raise Exception("[diff] chunksize is too small, diff cannot work!")
            log(f"found {fenwick_index} rows in clog; reading {chunkedRows} at a time")
            chunk1 = chunk2 = None
            fenwick_lowest = fenwick_index+1  # (right outisde file, hence why chunks are empty)

            aggregators = [SimpleNamespace(target=None, d=0)]  # stack of differing entries
            while True:
                if aggregators[-1].target == fenwick_index:  # all children in range now aggregated -> check
                    frame = aggregators.pop()
                    if frame.d != 0:
                        differing.add(frame.uuid)
                    continue  # stack was consumed -> repeat

                # Check top
                if fenwick_index == 0: break
                if fenwick_index < fenwick_lowest:  # load new chunk
                    baseRow = max(0, fenwick_index - chunkedRows)
                    rowsLoaded = fenwick_index - baseRow
                    chunk1, chunk2 = await asyncio.gather(
                        lib1.readAt('clog', Clog.BytesPerRow*baseRow, Clog.BytesPerRow*rowsLoaded),
                        lib2.readAt('clog', Clog.BytesPerRow*baseRow, Clog.BytesPerRow*rowsLoaded))
                    fenwick_lowest = baseRow + 1
                    log(f"loaded chunk at row {baseRow}")
                pos = Clog.BytesPerRow*(fenwick_index - fenwick_lowest)  # convert to chunk-relative zero-based position
                uuid1, uuid2 = chunk1[pos:pos+Clog.NonceOffset], chunk2[pos:pos+Clog.NonceOffset]
                agg1, agg2 = chunk1[pos+Clog.TokenOffset:pos+Clog.BytesPerRow], chunk2[pos+Clog.TokenOffset:pos+Clog.BytesPerRow]
                if uuid1 != uuid2: raise Exception("[diff] misaligned clogs!")

                delta = BtI(agg1) ^ BtI(agg2)
                aggregators[-1].d ^= delta
                target = fenwick_index - (fenwick_index & (-fenwick_index))  # newest entry not in this entry's range
                if delta != 0:
                    aggregators.append(SimpleNamespace(uuid=uuid1, target=target, d=delta))  # aggregate all children to filter out this entry's specific token
                    fenwick_index -= 1  # trust chain broken -> we must check this entry's range
                else:
                    fenwick_index = target  # skip this entry's range
        return differing

class LibObj:  # A libobj can be a local library or an online connection
    CHUNKSIZE = 1024 * 64  # 64KiB

    def __init__(self):
        self.clog = Clog(self)

    def realpath(self, subpath): return
    async def getbytes(self, subpath): return
        # returns the size of a file
        # => a file that doesn't exist has a size of 0
    async def binarysearch(self, subpath, baseOffset, rowsize, target): return
        # skips the first [baseOffset] bytes and then splits the remaining of the file
        # into blocks of [rowsize] bytes, using binary search to find one that starts
        # with [target]; returns match's offset, or None if no match
        # => returns None if file doesn't exist
    async def readAt(self, subpath, offset, size): return
        # => fails (undefined behavior) if file doesn't exist or is too small
    async def shiftAt(self, subpath, offset, size): return
        # removes a sequence of length [size] starting at (and including) offset [pos];
        # => fails (undefined behavior) if file doesn't exist or is too small
    @asynccontextmanager
    async def readstream(self, subpath): return
        # must yield a reader function (async reader :: int -> bytes)
        # => yields empty reader if file has a size of 0 (i.e. doesn't exist)
    async def updatestreamAbstract(self, subpath, reader, offset, truncate): return
        # inserts a sequence provided by [reader] at [offset], and optionally truncates anything afterwards
        # => fails (undefined behavior) if offset is bigger than size of file (if file doesn't exist its size is 0)
    async def move(self, path1, path2): return
        # shuld move <path1> into <path2>
        # does nothing if path1 doesn't exist or is empty, and fails if path2 already exists
    async def terminate(self): return
        # closes the library freeing the resources associated with it

    # Non-abstract methods; implementations shouldn't override these
    async def fileExists(self, subpath): return (await self.getbytes(subpath)) > 0
    async def updatestream(self, subpath, reader, offset = -1, truncate=False):
        if offset == -1:
            assert (not truncate)  # truncation isn't supported in append mode
            offset = await self.getbytes(subpath)
        await self.updatestreamAbstract(subpath, reader, offset, truncate)
    async def updateSync(self, subpath, sourcefSync, offset = -1, truncate=False):
        async def reader(n): return sourcefSync.read(n)
        await self.updatestream(subpath, reader, truncate=truncate, offset=offset)
    async def fileClear(self, subpath):
        if await self.fileExists(subpath):
            await self.updateSync(subpath, io.BytesIO(b''), offset = 0, truncate=True)

    async def fetchName(self, kind):
        if not await self.fileExists(kind.fname): return Library.NoneDate, "Unknown"
        async with self.readstream(kind.fname) as file:
            ndate = await file(Library.BytesHeader)
            name = await file(Library.BytesName)
            if len(name) == Library.BytesName:
                decoded = "this name is too long; rename to fix!"
            try:
                decoded = name.decode('utf-8')
            except UnicodeDecodeError:
                decoded = "an error occurred while decoding this name; rename to fix!"
            return ndate, decoded
    async def newElement(self, log, kindclass):
        uuid = kindclass.Btype + ctime()
        assert (type(uuid) == bytes)
        try:
            await self.clog.push(log, uuid)
        except (Clog.ElementNotSorted, Clog.AlreadyExists):
            return None  # -> failed to create element
        else:
            return uuid  # -> return uuid of created element

    async def copyFrom(self, log, source, subpath, destination=None):
        async with source.readstream(subpath) as sourceReader:
            await self.updatestream(destination or subpath, sourceReader, offset = 0, truncate=True)
        log(f"copied file {subpath} from {source.displayName} into {self.displayName}")

    async def gethash(self, subpath):
        md5 = hashlib.md5()
        async with self.readstream(subpath) as sourceReader:
            #await sourceReader(offset)
            while (chunk := await sourceReader(LibObj.CHUNKSIZE)):
                md5.update(chunk)
        return md5.digest()

class LibObjLocal(LibObj):
    async def terminate(self):
        return

    def __init__(self, path, readonly=False):
        super().__init__()
        self.libpath = path
        self.readonly = readonly
        self.displayName = f"{path}@"
        os.makedirs(self.libpath, exist_ok = True)
    def realpath(self, subpath):
        return self.libpath + '/' + subpath
    def onWrite(self):
        if self.readonly:
            #raise Exception(f"Error writing to {subpath}; library is read only")
            return True  # block writes but don't raise (silent readonly)

    async def getbytes(self, subpath):
        try:
            return os.stat(self.realpath(subpath)).st_size
        except FileNotFoundError:
            return 0
    async def binarysearch(self, subpath, baseOffset, rowsize, target: bytes):
        file_size = (await self.getbytes(subpath)) - baseOffset
        num_records = file_size // rowsize
        headersize = len(target)
        lo, hi = 0, num_records - 1
        try:
            with open(self.realpath(subpath), 'rb') as fileSync:
                while lo <= hi:
                    mid = (lo + hi) // 2
                    pos = rowsize*mid + baseOffset
                    
                    # read header at position
                    fileSync.seek(pos)
                    header = fileSync.read(headersize)
                    if header == target:
                        return pos
                    elif BtI(header) < BtI(target): lo = mid + 1
                    else: hi = mid - 1
        except FileNotFoundError:
            pass
        return None
    async def readAt(self, subpath, offset, size):
        with open(self.realpath(subpath), 'rb') as streamSync:
            streamSync.seek(offset)
            seq = streamSync.read(size)
            assert (len(seq) == size)
            return seq
    async def shiftAt(self, subpath, offset, size):
        if self.onWrite(): return
        total = await self.getbytes(subpath)
        if (offset+size) > total: raise Exception("Sequence to remove exceeds actual file")
        with open(self.realpath(subpath), 'rb+') as sinkSync:
            while True:
                sinkSync.seek(offset+size)  # place cursor right after sequence to remove
                shiftSeq = sinkSync.read(LibObj.CHUNKSIZE)  # read a chunk of data after the sequence
                sinkSync.seek(offset)  # place cursor right before sequence to remove
                if len(shiftSeq) == 0: break  # no more data after sequence -> shifting done
                sinkSync.write(shiftSeq)  # paste chunk (overwriting sequence to remove)
                offset += len(shiftSeq)  # increase offset to remove past this chunk and continue
            sinkSync.truncate()  # truncate to remove trailing before finishing
        if await self.getbytes(subpath) == 0:
            os.remove(self.realpath(subpath))  # empty file -> remove instead
    @asynccontextmanager
    async def readstream(self, subpath):
        if (await self.getbytes(subpath) == 0):
            async def reader(n): return b''
            yield reader
        else:
            with open(self.realpath(subpath), 'rb') as streamSync:
                async def reader(n): return streamSync.read(n)
                yield reader
    async def updatestreamAbstract(self, subpath, reader, offset, truncate):  # TODO: beautify
        if self.onWrite(): return

        path = self.realpath(subpath)
        tmppath = None
        isAtomicReplace = offset == 0 and truncate  # full file replacement -> make atomic
        with tempfile.NamedTemporaryFile(mode='wb+', dir=os.path.dirname(path), delete=not isAtomicReplace) as sinkSync:
            try:
                while (chunk := await reader(LibObj.CHUNKSIZE)):
                    sinkSync.write(chunk)
            except Exception as e:  # reader raised -> remove tempfile if necessry and re-raise
                if isAtomicReplace:
                    os.remove(sinkSync.name)
                raise e

            # put into file
            if isAtomicReplace:
                tmppath = sinkSync.name
            else:  # in-place write
                size = await self.getbytes(subpath)
                if offset > size: raise Exception(f"[updateStreamAbstract] offset {offset} is out of bounds ({size} bytes)!")
                if size == 0:
                    # if file doesn't exist, create it first
                    with open(path, 'wb') as f: pass
                with open(path, 'rb+') as f:
                    sinkSync.seek(0)
                    f.seek(offset)
                    while (chunk := sinkSync.read(LibObj.CHUNKSIZE)):
                        f.write(chunk)
                    if truncate: f.truncate()
        if isAtomicReplace:
            os.replace(tmppath, path)
            if (await self.getbytes(subpath)) == 0:  # don't keep empty files
                os.remove(path)

    async def move(self, path1, path2):
        if self.onWrite(): return
        if await self.getbytes(path1) == 0: return
        if await self.getbytes(path2) > 0: raise Exception(f"[move] file to move into already exists!")
        real1 = self.realpath(path1)
        real2 = self.realpath(path2)
        os.replace(real1, real2)

# Networking stuff! ------------------------------------------------------------------------------------------------------------------------------------------------

class LibObjRemote(LibObj):
    Handshake = b"Hello! This is a Kad device running NET protocol V1."
    Generic = b"Hello! This is a Kad device"

    PACKAGESIZELIMIT = 2 * LibObj.CHUNKSIZE

    class ConnectionClosed(Exception): pass

    async def terminate(self):
        self.writer.close()
        await self.writer.wait_closed()

    async def query(self, b, hook=None, qid=None, allowEmpty=False):
        if self.makeError: raise self.makeError()
        if qid is None: qid = self.getQid()  # no qid -> reserve one
        async with self.writelock:  # use the lock while sending query
            if hook is None:
                self.pending[qid] = asyncio.Future()
            else:
                self.buffers[qid] = hook
            self.writer.write(qid + ItB(Library.BytesHeader, len(b)) + b)
            await self.writer.drain()

        # now, after releasing the lock, we'll just wait for the reply to arrive    
        if hook is None:  # future query -> await and return response
            response = await self.pending[qid]
            if not allowEmpty:
                if len(response) == 0:
                    raise Exception("error: remote query failed (probably a client error)")
            return response
        else:  # stream query -> return qid right away
            return qid

    async def listen(self):  # receive and dispatch query replies
        try:
            while True:
                try:
                    r = await self.reader.readexactly(Library.BytesHeader*2)
                except asyncio.IncompleteReadError as e:
                    raise (LibObjRemote.ConnectionClosed() if len(e.partial) == 0 else e) from None
                reqid = r[:Library.BytesHeader]
                rsize = BtI(r[Library.BytesHeader:])
                assert (rsize < LibObjRemote.PACKAGESIZELIMIT)
                response = await self.reader.readexactly(rsize)
                if reqid in self.pending:  # query response received -> set result
                    self.pending.pop(reqid).set_result(response)
                elif reqid in self.buffers:
                    if rsize == 0:  # empty chunk -> stream finished
                        self.buffers[reqid].done()
                    else:
                        self.buffers[reqid].feed(response)
                else:
                    self.bd(f"(i) ignored unsolicited query response.")

        except Exception as e:
            self.makeError = lambda msg=repr(e): Exception(f"network error: {msg}")
            # unstuck awaiting tasks
            for i in self.pending.values(): i.set_exception(self.makeError())
            for h in self.buffers.values(): h.fail(self.makeError())

    def getQid(self):
        self.qcount += 1
        return ItB(Library.BytesHeader, self.qcount)
    def __init__(self, reader, writer, bd):
        super().__init__()
        self.qcount = 0  # counter for query IDs
        self.pending = {}
        self.buffers = {}
        self.reader = reader
        self.writer = writer
        self.makeError = None
        self.bd = bd
        self.writelock = asyncio.Lock()
    def realpath(self, subpath): raise Exception("remote libraries do not support realpath access")
    async def getbytes(self, subpath): return BtI(await self.query(b'net/getbytes' + subpath.encode('utf-8')))
    async def binarysearch(self, subpath, baseOffset, rowsize, target):
        response = await self.query(b'net/dobinary'
            + ItB(Library.BytesHeader, baseOffset)
            + ItB(Library.BytesHeader, rowsize)
            + ItB(Library.BytesHeader, len(target)) + target + subpath.encode('utf-8'),
            allowEmpty=True)
        if len(response) > Library.BytesHeader:
            raise Exception("[binarysearch] unexpected response from remote client!")
        elif len(response) == Library.BytesHeader:
            return BtI(response[:Library.BytesHeader])
    async def readAt(self, subpath, offset, size):
        response = await self.query(b'net/readsatp'
            + ItB(Library.BytesHeader, offset)
            + ItB(Library.BytesHeader, size) + subpath.encode('utf-8'))
        if len(response) != size:
            raise Exception("error fetching file data: remote library error")
        return response
    async def shiftAt(self, subpath, offset, size):
        response = await self.query(b'net/shiftatp'
            + ItB(Library.BytesHeader, offset)
            + ItB(Library.BytesHeader, size)
            + subpath.encode('utf-8'))
        assert (BtI(response) == 0)

    @asynccontextmanager
    async def readstream(self, subpath):
        hook = Hook()
        qid = await self.query(b'net/readsall' + subpath.encode('utf-8'), hook=hook)
        try:
            yield hook.reader
        finally:
            self.buffers.pop(qid, None)  # clean up once done

    async def updatestreamAbstract(self, subpath, reader, offset, truncate):
        # send each block one after the other without waiting for replies
        command = b'net/writeatp'
        assert (len(command) == 12)  # just in case
        qid = self.getQid()
        sent = 0
        while (chunk := await reader(LibObj.CHUNKSIZE)):
            async with self.writelock:
                sent += len(chunk)
                self.writer.write(qid + ItB(Library.BytesHeader, 12+len(chunk)) + command + chunk)
                await self.writer.drain()
        # now terminate the stream and make sure it was received correctly
        truncate = b'y' if truncate else b'n'
        assert (len(truncate) == 1)  # just in case
        response = await self.query(b'net/endwrite'
            + ItB(Library.BytesHeader, offset)
            + ItB(Library.BytesHeader, sent)  # send size to confirm whole stream integrity
            + truncate
            + subpath.encode('utf-8'), qid = qid)
        assert (BtI(response) == 0)

    async def move(self, path1, path2):
        p1 = path1.encode('utf-8')
        response = await self.query(b'net/inrename'
            + ItB(Library.BytesHeader, len(p1)) + p1 + path2.encode('utf-8'),
            allowEmpty=True)
        assert (BtI(response) == 0)

