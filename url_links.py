"""
notetaker:// links, so anything on the Mac can start or stop recording:
Apple's Shortcuts app (with its own keyboard shortcut), Siri, Raycast, Alfred, Stream Deck…

  notetaker://toggle    start or stop recording
  notetaker://start     start recording (does nothing if already recording)
  notetaker://stop      stop recording
  notetaker://open      show the Notetaker window
  notetaker://settings  show Settings
"""

import objc
from Foundation import NSAppleEventManager, NSObject


def _fourcc(s):
    return int.from_bytes(s.encode("ascii"), "big")


class _LinkHandler(NSObject):
    def initWithCallback_(self, callback):
        self = objc.super(_LinkHandler, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    @objc.typedSelector(b"v@:@@")
    def handleURL_withReplyEvent_(self, event, reply):
        try:
            url = event.paramDescriptorForKeyword_(_fourcc("----")).stringValue()
            self._callback(str(url))
        except Exception as e:
            print("Link error:", e)


_handler = None


def install(callback):
    """callback(url) is called on the main thread. Install before the app starts running."""
    global _handler
    _handler = _LinkHandler.alloc().initWithCallback_(callback)
    NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
        _handler, "handleURL:withReplyEvent:", _fourcc("GURL"), _fourcc("GURL"))
