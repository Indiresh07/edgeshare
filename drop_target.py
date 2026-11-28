"""GTK file drop target for the laptop's right edge."""
import queue
import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk

from transfer import local_paths, send_file


class DropTarget:
    def __init__(self, serial, width, height, dead_top, dead_bottom, tablet_input_state):
        if not Gtk.init_check(None)[0]:
            raise ValueError("GTK could not open the laptop display")

        self.serial = serial
        self.tablet_input_state = tablet_input_state
        self.width = width
        self.height = height
        self.top = dead_top
        self.bottom = height - dead_bottom
        self.hide_after = 0.0
        self.pending = set()
        self.files = queue.Queue()

        self.window = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.window.set_accept_focus(False)
        self.window.set_name("edgeshare-drop")
        label = Gtk.Label(label="Send to\ntablet")
        label.set_justify(Gtk.Justification.CENTER)
        self.window.add(label)
        style = Gtk.CssProvider()
        style.load_from_data(b"""
            #edgeshare-drop { background-color: #22445b; color: white; }
            #edgeshare-drop:drop(active) { background-color: #166547; }
        """)
        self.window.get_style_context().add_provider(style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        scale = self.window.get_scale_factor()
        right = (width + scale - 1) // scale
        top = (dead_top + scale - 1) // scale
        strip_width = min(108, right)
        self.window.set_default_size(strip_width, max(1, self.bottom // scale - top))
        self.window.move(right - strip_width, top)
        # Map the target before the drag reaches it so the source can discover it.
        self.approach_x = width - (strip_width + 64) * scale
        self.uri_target = Gdk.Atom.intern("text/uri-list", False)
        self.window.drag_dest_set(
            Gtk.DestDefaults.MOTION | Gtk.DestDefaults.HIGHLIGHT,
            [Gtk.TargetEntry.new("text/uri-list", 0, 0)], Gdk.DragAction.COPY)
        self.window.connect("drag-drop", self._drop)
        self.window.connect("drag-data-received", self._received)
        threading.Thread(target=self._send, daemon=True).start()

    def update(self, x, y, held):
        """Poll on the GTK main thread. Coordinates are physical X11 root pixels."""
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        near = x >= self.approach_x and self.top <= y < self.bottom
        if held and near:
            if not self.window.get_visible():
                self.window.show_all()
            self.hide_after = time.monotonic() + 0.25
        elif self.window.get_visible() and not self.pending:
            if held or time.monotonic() >= self.hide_after:
                self.window.hide()

    def _drop(self, widget, context, x, y, timestamp):
        if not (context.get_actions() & Gdk.DragAction.COPY
                and self.uri_target in context.list_targets()):
            return False
        self.pending.add(context)
        widget.drag_get_data(context, self.uri_target, timestamp)
        return True

    def _received(self, widget, context, x, y, selection, info, timestamp):
        try:
            paths = local_paths(selection.get_uris() or [])
        except (OSError, ValueError) as error:
            print(f"edgeshare: drop rejected: {error}", file=sys.stderr, flush=True)
            accepted = False
        else:
            for path in paths:
                self.files.put(path)
            accepted = bool(paths)
        finally:
            self.pending.discard(context)
        # Acknowledge queueing immediately. Never request deletion from the drag source.
        Gtk.drag_finish(context, accepted, False, timestamp)
        self.window.hide()

    def _send(self):
        while True:
            path = self.files.get()
            try:
                print(f"edgeshare: copying {path.name!r} to tablet", flush=True)
                destination = send_file(self.serial, path, self.tablet_input_state)
                print(f"edgeshare: copied to {destination!r}", flush=True)
            except (OSError, ValueError) as error:
                print(f"edgeshare: could not copy {path.name!r}: {error}", file=sys.stderr, flush=True)
            finally:
                self.files.task_done()
