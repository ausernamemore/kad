from types import SimpleNamespace
import curses
import asyncio
from wcwidth import wcswidth

# TODO: fix Container division shenanigans when rendering!

class Color:
    NONE = -1
    BLACK = curses.COLOR_BLACK
    RED = curses.COLOR_RED
    GREEN = curses.COLOR_GREEN
    YELLOW = curses.COLOR_YELLOW
    BLUE = curses.COLOR_BLUE
    MAGENTA = curses.COLOR_MAGENTA
    CYAN = curses.COLOR_CYAN
    WHITE = curses.COLOR_WHITE

class Widget:
    def __init__(self):
        self.env = None
    def placeAt(self, newenv):
        self.env = newenv
        self.draw()

    def addFixedBelow(self, height, fixed):
        return Fixed(fixed, self, height, pos='top')
    def addFixedAbove(self, height, fixed):
        return Fixed(fixed, self, height, pos='bottom')
    def addFixedRight(self, width, fixed):
        return Fixed(fixed, self, width, pos='left')
    def addFixedLeft(self, width, fixed):
        return Fixed(fixed, self, width, pos='right')
    def withStyle(self, style):
        return Style(style, self)

    def draw(self): pass  # abstract method

class Wrapper(Widget):
    def __init__(self, body):
        super().__init__()
        self.body = body
    def swap(self, body):
        self.body.placeAt(None)
        self.body = body
        self.draw()
    def draw(self):
        self.body.placeAt(self.env)

class PopupList(Widget):
    def __init__(self, base, sid="PopupList"):
        super().__init__()
        self.base = base
        self.rows = []
        self.sid = sid
    def setrows(self, rows):
        self.rows = rows
        self.draw()
    def draw(self):
        if self.env is None:
            self.base.placeAt(None)
            return
        s = len(self.rows)
        if self.env.size[0] > s:
            self.base.placeAt(self.env.derive(
                self.env.origin[0]+s,
                self.env.origin[1],
                self.env.size[0]-s,
                self.env.size[1]))
        if self.rows:
            color = self.env.getStyle(self.sid)
            for c, r in enumerate(self.rows):
                if c > self.env.size[0]: break  # no more space -> can't draw any more
                text = r.ljust(self.env.size[1])[:self.env.size[1]]
                self.env.screen.std.addstr(self.env.origin[0]+c, self.env.origin[1], text, color)

class Fixed(Widget):
    def __init__(self, fixed, free, count, pos):
        super().__init__()
        self.pos = pos
        self.count = count
        self.fixed = fixed
        self.free = free
    def draw(self):
        if self.pos == 'top':
            if self.env and self.env.size[0] >= self.count:
                self.free.placeAt(self.env.derive(
                    self.env.origin[0], self.env.origin[1],
                    self.env.size[0]-self.count, self.env.size[1]))
                self.fixed.placeAt(self.env.derive(
                    self.env.origin[0]+self.env.size[0]-self.count, self.env.origin[1],
                    self.count, self.env.size[1]))
                return
        elif self.pos == 'bottom':
            if self.env and self.env.size[0] >= self.count:
                self.free.placeAt(self.env.derive(
                    self.env.origin[0]+self.count, self.env.origin[1],
                    self.env.size[0]-self.count, self.env.size[1]))
                self.fixed.placeAt(self.env.derive(
                    self.env.origin[0], self.env.origin[1],
                    self.count, self.env.size[1]))
                return
        elif self.pos == 'left':
            if self.env and self.env.size[1] >= self.count:
                self.free.placeAt(self.env.derive(
                    self.env.origin[0], self.env.origin[1],
                    self.env.size[0], self.env.size[1]-self.count))
                self.fixed.placeAt(self.env.derive(
                    self.env.origin[0], self.env.origin[1]+self.env.size[1]-self.count,
                    self.env.size[0], self.count))
                return
        elif self.pos == 'right':
            if self.env and self.env.size[1] >= self.count:
                self.free.placeAt(self.env.derive(
                    self.env.origin[0], self.env.origin[1]+self.count,
                    self.env.size[0], self.env.size[1]-self.count))
                self.fixed.placeAt(self.env.derive(
                    self.env.origin[0], self.env.origin[1],
                    self.env.size[0], self.count))
                return

        # otherwise -> nothing to draw
        self.fixed.placeAt(None)
        self.free.placeAt(None)


class Container(Widget):
    def __init__(self, vertical):
        super().__init__()
        self.entries = []
        self.total = 0
        self.isReady = False
        self.vertical = vertical
    def add(self, weight, body):
        if self.isReady: raise Exception("[container] .add called after ready")
        self.entries.append((weight, body))
        self.total += weight
        return self
    def ready(self):
        if self.isReady: raise Exception("[container] .ready called after ready")
        if not self.entries: raise Exception("[container] .ready called but no entries added")
        self.isReady = True
        self.draw()
        return self
    def draw(self):
        if (not self.isReady) or self.env is None:
            for (weight, widget) in self.entries:
                widget.placeAt(None)
        else:
            full = self.env.size[0] if self.vertical else self.env.size[1]
            c = 0
            for (p, (weight, widget)) in enumerate(self.entries, 1):
                s = (full - c) if p == len(self.entries) else int(full*weight/self.total)
                if self.vertical:
                    widget.placeAt(self.env.derive(self.env.origin[0]+c, self.env.origin[1], s, self.env.size[1]))
                else:
                    widget.placeAt(self.env.derive(self.env.origin[0], self.env.origin[1]+c, self.env.size[0], s))
                c += s

class Box(Widget):
    def __init__(self, body, title=None, sid="Box"):
        super().__init__()
        self.body = body
        self.title = title
        self.sid = sid
    def draw(self):
        if self.env is None or self.env.size[0] < 2 or self.env.size[1] < 2:
            self.body.placeAt(None)
            return  # no space to draw -> ignore

        botborder = (self.env.size[1]-2) * "═"
        topborder = (" " + self.title + " ")[:self.env.size[1]-2].ljust(self.env.size[1]-2, "═") if self.title else botborder

        color = self.env.getStyle(self.sid)
        self.env.screen.std.addstr(self.env.origin[0], self.env.origin[1], "╔" + topborder + "╗", color)
        middle = "║" + (self.env.size[1]-2)*" " + "║"
        for i in range(1, self.env.size[0] - 1):
            self.env.screen.std.addstr(self.env.origin[0] + i, self.env.origin[1], middle, color)
        self.env.screen.std.addstr(self.env.origin[0] + self.env.size[0] - 1, self.env.origin[1], "╚" + botborder + "╝", color)
        self.env.screen.dirty()
        self.body.placeAt(self.env.derive(
            self.env.origin[0]+1, self.env.origin[1]+1, self.env.size[0]-2, self.env.size[1]-2))

class ProgressBar(Widget):
    def __init__(self, sid="ProgressBar", prog=0):
        super().__init__()
        self.prog = prog
        self.sid = sid
    def draw(self):
        if self.env is None or self.env.size[0] < 1 or self.env.size[1] < 1:
            return  # no space to draw -> ignore
        rounded = round(self.env.size[1] * min(1, max(0, self.prog)))
        if self.sid not in self.env.style: raise Exception(f"[progressbar] no set style for sid <{self.sid}>")
        colorOn, colorOff = self.env.style[self.sid]
        for c in range(0, self.env.size[0]):  # fill other columns with empty space
            self.env.screen.std.addstr(self.env.origin[0]+c, self.env.origin[1], rounded * " ",
                self.env.screen.getColorPair(Color.NONE, colorOn))
            self.env.screen.std.addstr(self.env.origin[0]+c, self.env.origin[1]+rounded, (self.env.size[1] - rounded) * " ",
                self.env.screen.getColorPair(Color.NONE, colorOff))
        self.env.screen.dirty()

class Style(Widget):
    def __init__(self, style, body):
        super().__init__()
        self.style = style
        self.body = body
    def draw(self):
        if self.env is None:
            self.body.placeAt(None)
        else:
            self.body.placeAt(Env(
                self.env.screen,
                self.env.origin[0],
                self.env.origin[1],
                self.env.size[0],
                self.env.size[1],
                style=self.style))

class Text(Widget):
    """ TODO: allow specifying these attributes:
    stdscr.addstr(0, 0, "Bold", curses.A_BOLD)
    stdscr.addstr(1, 0, "Underline", curses.A_UNDERLINE)
    stdscr.addstr(2, 0, "Dim", curses.A_DIM)
    """
    def __init__(self, text, sid="Text", align='left'):
        super().__init__()
        self.text = text
        self.sid = sid
        self.align = align
    def draw(self):
        if self.env is None or self.env.size[0] < 1 or self.env.size[1] < 1:
            return  # no space to draw -> ignore
        total = self.env.size[0] * self.env.size[1]
        text = self.text.replace('\x00', '')
        while (pad := total - wcswidth(text)) < 0:
            text = text[:-1]  # cut off last UTF code point until it fits in the screen!
        remaining = (
            (text + pad*" ") if self.align == 'left' else
            (pad*" " + text) if self.align == 'right' else
            ((pad//2)*" " + text + ((pad+1)//2)*" ")  # centered
        )
        for c in range(self.env.size[0]):
            row = remaining[:self.env.size[1]]
            remaining = remaining[self.env.size[1]:]
            self.env.screen.std.addstr(self.env.origin[0]+c, self.env.origin[1], row,
                self.env.getStyle(self.sid))
        self.env.screen.dirty()

class List(Widget):
    def __init__(self, fetch, size=0, sid="List"):
        super().__init__()
        self.pos = -1
        self.size = size
        self.fetch = fetch
        self.drawn = []
        self.sid = sid

    #def getScroll(self): return self.pos if self.pos < self.size else None        DEPRECATED
    def onScroll(self): return 0 <= self.pos < self.size
    def scrollUp(self, wrap=True):
        if self.pos == -1:
            if wrap: self.scrollSet(self.size-1)
        else:
            self.scrollSet(self.pos - 1)
    def scrollDown(self, wrap=True):
        if self.pos >= self.size-1:
            if wrap: self.scrollSet(-1)
        else:
            self.scrollSet(self.pos + 1)
    def scrollSet(self, pos=None):
        if pos is None: pos = -1  # top
        if not (-1 <= pos < self.size): raise Exception(f"[scroll] Scroll index ({pos}) is out of bounds (-1:{self.size})")
        self.pos = pos
        self.draw()

    def draw(self):
        assert (self.size >= 0)
        for i in self.drawn: i.placeAt(None)
        self.drawn.clear()

        if self.env is None or self.env.size[0] < 2 or self.env.size[1] < 1:
            return  # nothing to draw

        color = self.env.getStyle(self.sid)
        middle = (self.env.size[0]-2) // 2  # -> this is the index where the selected element is drawn

        self.env.screen.std.addstr(self.env.origin[0], self.env.origin[1],
            ("▲" if self.pos > middle else " ").ljust(self.env.size[1]), color)

        i = self.pos - middle  # -> middle tells us how many elements fit above selected one
        for c in range(1, self.env.size[0]-1):  # for each list column
            element = self.fetch(i) if 0 <= i < self.size else None
            if element:
                element.placeAt(self.env.derive(
                    self.env.origin[0]+c, self.env.origin[1]+1, 1, self.env.size[1]-1))
                self.drawn.append(element)
            else:
                self.env.screen.std.addstr(self.env.origin[0]+c, self.env.origin[1]+1, " ".ljust(self.env.size[1]-1), color)
            self.env.screen.std.addstr(self.env.origin[0]+c, self.env.origin[1], " ", color)
        
            i += 1

        self.env.screen.std.addstr(self.env.origin[0]+self.env.size[0]-1, self.env.origin[1],
            ("▼" if i < self.size+1 else " ").ljust(self.env.size[1]), color)
        self.env.screen.dirty()

class Shared:
    class Instance(Widget):
        def __init__(self, parent):
            super().__init__()
            self.parent = parent
        def draw(self):
            if self.env is None:
                self.parent.forks.discard(self)
            else:
                self.parent.forks.add(self)
                self.parent.body.placeAt(self.env)
                self.parent.body.placeAt(None)

    def __init__(self, body):
        self.body = body
        self.forks = set()
    def draw(self):  # forward .draw() to all active forks
        for i in self.forks: i.draw()
    def fork(self):
        return Shared.Instance(self)

class Env:
    def __init__(self, screen, originY, originX, sizeH, sizeW, style={}):
        self.screen = screen
        self.origin = (originY, originX)
        self.size = (sizeH, sizeW)
        self.style = style
    def derive(self, oy, ox, sh, sw):
        return Env(self.screen, oy, ox, sh, sw, style=self.style)
    def getStyle(self, sid):
        if sid not in self.style: raise Exception(f"[env] no set style for <{sid}>")
        fg, bg = self.style[sid]
        return self.screen.getColorPair(fg, bg)

class Screen:
    def __init__(self, stdscr):
        self.std = stdscr
        self.isDirty = False

        self.beat = None
        self.onkey = None
        self.panics = None

        curses.curs_set(0)  # hide terminal cursor
        stdscr.keypad(True)  # enables arrows
        stdscr.nodelay(True)  # make .getch() non-blocking

        curses.start_color()
        curses.use_default_colors()
        self.colorpairs = {}

    def getColorPair(self, fg, bg):
        if (fg, bg) not in self.colorpairs:
            n = len(self.colorpairs)+1
            curses.init_pair(n, fg, bg)
            self.colorpairs[(fg, bg)] = curses.color_pair(n)
        return self.colorpairs[(fg, bg)]

    def dirty(self): self.isDirty = True
    def setNewSize(self):
        h, w = self.std.getmaxyx()
        self.std.clear()
        self.main.placeAt(None)
        self.main.placeAt(Env(self, 0, 0, h-1, w))  # redraw whole scene

    async def mainloop(self, appInit):
        self.main = await appInit(self)
        self.setNewSize()
        
        while True:
            if self.panics: raise self.panics
            if self.beat: self.beat()
            if self.isDirty:  # buffer changed -> redraw
                self.isDirty = False
                self.std.refresh()

            try:
                key = self.std.get_wch()
            except curses.error:  # no event -> keep waiting
                await asyncio.sleep(1/20)
            else:
                if key == curses.KEY_RESIZE:
                    self.setNewSize()
                elif self.onkey:
                    self.onkey(key)

class K:
    BACKSPACE = curses.KEY_BACKSPACE
    ESCAPE = 27
    TAB = "\t"#9
    BTAB = curses.KEY_BTAB
    DEL = curses.KEY_DC
    DELALL = "\x08"
    UP = curses.KEY_UP
    DOWN = curses.KEY_DOWN
    LEFT = curses.KEY_LEFT
    RIGHT = curses.KEY_RIGHT
    RETURN = "\n"#10
    AVPAG = 338
    REPAG = 339
    LEFTALL = 546
    RIGHTALL = 561

def StartWindow(appInit):
    try:
        curses.wrapper(lambda stdscr: asyncio.run(Screen(stdscr).mainloop(appInit)))
    except KeyboardInterrupt:
        pass

## High-level classes (very specific to some application types)

class PageLike:
    def __init__(self, initial):
        self.pages = [initial]
        self.wrap = Wrapper(Widget())
        self.widget = Box(self.wrap)
        self.setPage(initial)

    def active(self): return self.wrap.body
    def setPage(self, widget):
        self.wrap.swap(widget)
        self.widget.title = ' '.join((f"[{p}]" if i is widget else f" {p} ") for p, i in enumerate(self.pages, 1))
        self.widget.draw()
    def pushPage(self, widget):
        self.pages.append(widget)
        self.setPage(widget)

    def onkeyIsNormal(self, key, onQuit=None):
        if key == 'q':  # page.pop
            if onQuit: onQuit()
            if len(self.pages) > 1:
                self.pages.remove(self.wrap.body)
                self.setPage(self.pages[-1])
            else:
                return True
        elif key == K.TAB:  # page.next
            curr = self.pages.index(self.wrap.body)
            self.setPage(self.pages[(curr+1)%len(self.pages)])
        elif key == K.BTAB:  # page.prev
            curr = self.pages.index(self.wrap.body)
            self.setPage(self.pages[(curr-1)%len(self.pages)])
        else:
            return True

class VimLike:
    class Parser:
        @staticmethod
        def Choice(options, sid="Vim:ActionChoice"):
            # options :: { char: (str, () -> VimLike.Parser?) }
            return VimLike.Parser(sid=sid,
                rows=[f"[{VimLike.tochar(char)}] - {ref}" for (char, (ref, _)) in options.items()],
                then=lambda k:
                    (options[k][1] if isinstance(options[k][1], VimLike.Parser) else options[k][1]()) if k in options
                    else VimLike.Parser.Error())
        @staticmethod
        def Digit(reason, then, offset="", endkey=K.RETURN):
            endchar = VimLike.tochar(endkey)
            return VimLike.Parser(sid="Vim:ActionNumeric", rows=[f"[digit|{endchar}] - {reason}"], then=lambda k:
                (then(int(offset)) if offset else VimLike.Parser.Error()) if k == endkey else
                VimLike.Parser.Digit(reason, then, offset=offset+k, endkey=endkey) if isinstance(k, str) and k.isdigit() else
                VimLike.Parser.Error())
        @staticmethod
        def Error(rows=[]):
            return VimLike.Parser(sid="Vim:ActionError", rows=rows, then=lambda k: VimLike.Parser.Error(rows))
        @staticmethod
        def String(reason, then, offset="", endkey=K.RETURN):
            endchar = VimLike.tochar(endkey)
            return VimLike.Parser(sid="Vim:ActionString", rows=[f"[char|{endchar}] - {reason}"], then=lambda k:
                then(offset) if k == endkey else
                VimLike.Parser.Choice({
                    '\\': ("escape backslash", VimLike.Parser.String(reason, then, offset=offset+"\\", endkey=endkey)),
                    endchar: ("escape terminal", VimLike.Parser.String(reason, then, offset=offset+endchar, endkey=endkey))
                }, sid="Vim:ActionString") if k == "\\" else
                VimLike.Parser.String(reason, then, offset=offset+k, endkey=endkey) if isinstance(k, str) else
                VimLike.Parser.Error())
        @staticmethod
        def Confirm(reason, then):
            return VimLike.Parser(sid="Vim:ActionConfirm", rows=[f"[y] - {reason}"], then=lambda k:
                then() if k == "y" else VimLike.Parser.Error())

        def __init__(self, rows, then, sid="Vim:Text"):
            self.rows = rows
            self.then = then
            self.sid = sid

    @staticmethod
    def tochar(key):
        if isinstance(key, str) and key.isprintable(): return key
        # special keys
        return (
            "(tab)" if key == K.TAB else
            "(btab)" if key == K.BTAB else
            "(return)" if key == K.RETURN else
            "(up)" if key == K.UP else
            "(down)" if key == K.DOWN else
            "(left)" if key == K.LEFT else
            "(right)" if key == K.RIGHT else
            "(del)" if key == K.DEL else
            "(ctrldel)" if key == K.DELALL else
            f"({ascii(key)}??)")

    def __init__(self, inner, mainparser):
        self.mainparser = mainparser
        self.focustext = Text("this text shouldn't be visible :P")
        self.popup = PopupList(inner, sid="Vim:Hints")
        self.widget = self.popup.addFixedAbove(1, self.focustext)
        self.autocomplete = []
        self.memory = []
        self.setFrame(None)

    def setFrame(self, newframe):
        if newframe is None:  # clear autocomplete when going back to mainparser
            self.autocomplete.clear()
        self.framestack = newframe or SimpleNamespace(prev=None, parser=self.mainparser, prefix="vim> ")
        if not isinstance(self.framestack.parser, VimLike.Parser):
            raise Exception("[setFrame] Frame must be a Parser object")
        self.focustext.sid = self.framestack.parser.sid
        self.focustext.text = self.framestack.prefix
        if self.autocomplete: self.focustext.text += f"_{''.join(VimLike.tochar(key) for key in reversed(self.autocomplete))}"
        self.focustext.draw()
        self.popup.setrows([" "*len(self.framestack.prefix) + r for r in self.framestack.parser.rows])

    def onkey(self, key):
        if key == K.DELALL:
            self.setFrame(None)
        elif key == K.BACKSPACE:
            if self.framestack.prev:
                self.setFrame(self.framestack.prev[0])

        elif key == K.LEFT and self.framestack.prev:  # save to autocomplete and rollback
            frame, key = self.framestack.prev
            self.autocomplete.append(key)
            self.setFrame(frame)
        elif key == K.RIGHT and self.autocomplete:  # fill from autocomplete
            self.onkey(self.autocomplete.pop())
        elif key == K.RIGHTALL and self.autocomplete:  # fill all from autocomplete
            while self.autocomplete:
                self.onkey(self.autocomplete.pop())

        elif key == K.UP and self.memory:
            if self.memory:
                if self.framestack is self.memory[-1]:
                    self.memory.insert(0, self.memory.pop())  # cycle history
                self.setFrame(self.memory[-1])
        elif key == K.DOWN:
            self.memory.append(self.framestack)
            self.setFrame(None)
        else:
            if (newparser := self.framestack.parser.then(key)):
                self.setFrame(SimpleNamespace(
                key=key,
                prev=(self.framestack, key),
                parser=newparser,
                prefix = self.framestack.prefix + VimLike.tochar(key)))
            else:
                self.setFrame(None)

class Grid(Widget):  # custom widget to draw grid; updates whole env each time
    def __init__(self, getAt):
        super().__init__()
        self.grid = []
        self.getAt = getAt
        self.center = SimpleNamespace(x=0,y=0)  # what coords are is center/player at?
    def draw(self):
        if self.env is None: return
        if self.env.size[0] < 1 or self.env.size[1] < 1: return
        startX = self.center.x - self.env.size[1]//2
        startY = self.center.y - self.env.size[0]//2
        for off0 in range(self.env.size[0]):
            for off1 in range(self.env.size[1]):
                style, char = self.getAt(x=startX+off1, y=startY+off0)
                if len(char) != 1: raise Exception(f"[getAt] invalid character {char}!")
                self.env.screen.std.addstr(
                    self.env.origin[0]+off0,
                    self.env.origin[1]+off1,
                    char,
                    self.env.getStyle(style))
        self.env.screen.dirty()
    def reloadAt(x, y):  # TODO: update just the provided (x,y) position (if shown)
        if self.env is None: return
        absX = x + self.center.x
        absY = y + self.center.y
        if not (0 <= absX < self.env.size[0] and 0 <= absY < self.env.size[1]): return
        style, char = self.getAt(x=absX, y=absY)
        if len(char) != 1: raise Exception(f"[getAt] invalid {char}!")
        self.env.screen.std.addstr(
            self.env.origin[0]+absX,
            self.env.origin[1]+absY,
            char,
            self.env.getStyle(style))
        self.env.screen.dirty()



class Logger:
    def __init__(self, stylesheet, parent=None, row=None, identation=""):
        self.contains = 0
        self.limit = 0
        self.children = []
        self.collapsed = False
        if parent is not None and not isinstance(parent, Logger): raise Exception("[Logger] logger parent should be another logger!")
        self.listener = parent.modify if parent else None
        self.stylesheet = stylesheet
        self.row = row
        if row is not None:
            self.wcollapsed = row.withStyle(stylesheet.co)
            self.wfocused = row.withStyle(stylesheet.hi)
            self.wexpanded = row.withStyle(stylesheet.ex)
        self.identation = identation
    def modify(self, delta):
        self.contains += delta
        if not self.collapsed:
            if self.listener:
                self.listener(delta)
    def push(self, row):
        row.text = self.identation + ("├ " if self.children else "└ ") + row.text
        prefix = self.identation + ("│ " if self.children else "  ")
        self.children.append(Logger(self.stylesheet, parent=self, row=row, identation=prefix))
        if len(self.children) > self.limit > 0:
            self.children.pop(0)
            self.modify(0)
        else:
            self.modify(1)
        return self.children[-1]
    def log(self, msg, sid, limit=0):
        lines = msg.splitlines()
        child = self.push(Text(lines[0], sid))
        for line in reversed(lines[1:]):
            child.push(Text(line, sid))
        if limit > 0: child.limit = len(child.children) + limit
        return child

    def getAtIndex(self, index):
        for i in reversed(self.children):
            if index == 0: return i
            index -= 1
            if not i.collapsed:
                if index < i.contains: return i.getAtIndex(index)
                index -= i.contains
        raise Exception("[Logger->getAtIndex] out of bounds!")

    def deriveList(self, sid):
        if self.listener: raise Exception("[Logger->deriveList] logger already has a listener!")
        def fetch(index):
            logger = self.getAtIndex(index)
            return (
                logger.wfocused if index == scroll.pos else
                logger.wcollapsed if logger.collapsed else
                logger.wexpanded)
        scroll = List(fetch, 0, sid=sid)
        def update(delta):
            scroll.size += delta
            scroll.scrollSet(scroll.pos)
        self.listener = update
        return scroll

    def toggleCollapsed(self):
        if self.collapsed:  # currently collapsed -> expand  (only if it has children)
            self.collapsed = False
            if self.contains > 0: self.listener(self.contains)
        else:  # currently expanded
            if self.contains > 0: self.listener(-self.contains)
            self.collapsed = True

