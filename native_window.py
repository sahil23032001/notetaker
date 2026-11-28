"""
Notetaker's own window.

The Meetings page is built with web technology, but here it is shown inside a
normal Mac window (using the same WebKit engine Safari uses), so no browser opens.
"""

from AppKit import (
    NSAlert, NSApplication, NSBackingStoreBuffered, NSMakeRect, NSMenu, NSMenuItem,
    NSViewHeightSizable, NSViewWidthSizable, NSWindow, NSWindowStyleMaskClosable,
    NSWindowStyleMaskMiniaturizable, NSWindowStyleMaskResizable, NSWindowStyleMaskTitled,
)
from Foundation import NSURL, NSObject, NSURLRequest
from WebKit import WKWebView, WKWebViewConfiguration

ACTIVATION_REGULAR = 0    # shows a Dock icon and menu bar while the window is open
ACTIVATION_ACCESSORY = 1  # menu-bar only


class _Dialogs(NSObject):
    """Lets the page's confirm()/alert() show real Mac dialogs (WebKit shows nothing by default)."""

    def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(
            self, webview, message, frame, done):
        alert = NSAlert.alloc().init()
        alert.setMessageText_(message)
        alert.runModal()
        done()

    def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(
            self, webview, message, frame, done):
        alert = NSAlert.alloc().init()
        alert.setMessageText_(message)
        alert.addButtonWithTitle_("OK")
        alert.addButtonWithTitle_("Cancel")
        done(alert.runModal() == 1000)  # 1000 = first button


class _WindowEvents(NSObject):
    def windowWillClose_(self, notification):
        # back to a menu-bar-only app once the window is closed
        NSApplication.sharedApplication().setActivationPolicy_(ACTIVATION_ACCESSORY)


def _install_menus():
    """Without an Edit menu, ⌘C / ⌘V / ⌘A don't work in text boxes (e.g. pasting API keys)."""
    main = NSMenu.alloc().init()

    def submenu(title, items):
        top = NSMenuItem.alloc().init()
        menu = NSMenu.alloc().initWithTitle_(title)
        for label, action, key in items:
            menu.addItemWithTitle_action_keyEquivalent_(label, action, key)
        top.setSubmenu_(menu)
        main.addItem_(top)

    submenu("Notetaker", [("Close Window", "performClose:", "w"),
                          ("Quit Notetaker", "terminate:", "q")])
    submenu("Edit", [("Undo", "undo:", "z"), ("Redo", "redo:", "Z"),
                     ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                     ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")])
    NSApplication.sharedApplication().setMainMenu_(main)


class NativeWindow:
    """One reusable window. Call everything here on the main thread."""

    def __init__(self):
        self.window = None
        self.webview = None
        _install_menus()

    def _create(self, url):
        style = (NSWindowStyleMaskTitled | NSWindowStyleMaskClosable
                 | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable)
        w = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 1180, 780), style, NSBackingStoreBuffered, False)
        w.setTitle_("Notetaker")
        w.setReleasedWhenClosed_(False)
        w.setMinSize_((720, 480))
        w.center()
        w.setFrameAutosaveName_("NotetakerMain")  # remembers size and position
        self._events = _WindowEvents.alloc().init()
        w.setDelegate_(self._events)

        wv = WKWebView.alloc().initWithFrame_configuration_(
            w.contentView().bounds(), WKWebViewConfiguration.alloc().init())
        wv.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self._dialogs = _Dialogs.alloc().init()
        wv.setUIDelegate_(self._dialogs)
        w.contentView().addSubview_(wv)
        wv.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(url)))
        self.window, self.webview = w, wv

    def show(self, url):
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(ACTIVATION_REGULAR)
        if self.window is None:
            self._create(url)
        self.window.makeKeyAndOrderFront_(None)
        app.activateIgnoringOtherApps_(True)

    def visible(self):
        return self.window is not None and bool(self.window.isVisible())
