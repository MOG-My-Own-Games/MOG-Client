"""A page shown as a smaller card laid over the page beneath it, which stays in view behind a dimmed backdrop. It is
still a page of the window (Back, Esc and the pad's B close it, and the stack of pages counts it), only drawn small."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from mog_client.gui import focusguard

MAX_WIDTH = 780
MAX_HEIGHT = 540
COMPACT_HEIGHT_SHARE = 0.94  # a compact card may take more of the window than a full-size one: it is only as tall as it needs
COMPACT_WIDTH = 560  # a question or a short menu: a card as big as what it holds, not the full-size one
SHARE = 0.82  # of the window, at most


class FitScrollArea(QScrollArea):
    """A scroll area that asks for as much room as what it holds, so a card sizes itself to a tall menu and
    scrolls it only when the window is too short for it."""

    def __init__(self, content: QWidget) -> None:
        super().__init__()
        self.setWidget(content)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")

    def sizeHint(self) -> QSize:
        return self.widget().sizeHint() + QSize(self.verticalScrollBar().sizeHint().width(), 8)  # a little over, so a menu that fits shows no scrollbar


class ModalHost(QWidget):
    """Holds one page at a time in a centred card; a click on the backdrop asks to close it."""

    dismissed = Signal()

    def __init__(self, parent: QWidget, suspended: Callable[[], bool] = lambda: False) -> None:
        super().__init__(parent)
        self.suspended = suspended  # true while a message, the playing message or the busy one is over the card and has the focus
        self.setObjectName("modalHost")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.page: QWidget | None = None
        self.card = QFrame(self)
        self.card.setObjectName("modalCard")
        self.title = QLabel()
        self.title.setObjectName("modalTitle")
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.dismissed)
        self.body = QVBoxLayout(self.card)
        self.body.setContentsMargins(18, 14, 18, 14)
        self.body.addWidget(self.title)
        self.hide()
        QApplication.instance().focusChanged.connect(self._keep_focus)

    @property
    def showing(self) -> bool:
        return self.isVisible()

    def show_page(self, page: QWidget, title: str, back: bool = False) -> None:
        """`back` says the page was opened from another card, which its button returns to: it reads Back, not Close."""
        if self.page is not page:
            self.release()
            self.page = page
            self.body.insertWidget(1, page)
            self._place_close_button(page)
            self.close_button.setVisible(getattr(page, "show_close", True))
            page.show()
            self._chain_close_button(page)
        self.close_button.setText(getattr(page, "close_text", None) or ("Back" if back else "Close"))
        danger = bool(getattr(page, "close_danger", False))  # a card whose way out abandons something reads in red
        self.close_button.setProperty("danger", danger)
        self.close_button.style().unpolish(self.close_button)
        self.close_button.style().polish(self.close_button)
        self.title.setText(title)
        self.fit_to_parent()
        self.show()
        self.raise_()

    def _place_close_button(self, page: QWidget) -> None:
        """Below the page, or, for a page with a row of buttons of its own (OK, Done), in that row after them."""
        row = getattr(page, "button_row", None)
        if row is None:
            self.body.addWidget(self.close_button, 0, Qt.AlignHCenter)
            return
        index = row.count()
        if index and row.itemAt(index - 1).spacerItem() is not None:
            index -= 1  # before the stretch that centres the row
        row.insertWidget(index, self.close_button)

    def _chain_close_button(self, page: QWidget) -> None:
        """Put the Close button right after the page's last control in the focus chain. The button is made once and reused,
        so its place in the chain is where the first page left it, and a page built later comes after it: Down from that
        page's last control would then leave the card, and the pad could never reach Close."""
        if self.close_button.parentWidget() is not self.card:
            return  # in the page's own row of buttons: already in its chain

        controls = [w for w in page.findChildren(QWidget) if w.focusPolicy() != Qt.NoFocus and w.isVisibleTo(self)]
        if not controls:
            return
        run = controls[0]  # walk back to the start of the page's stretch of the chain, then forward to its end
        for _ in range(10000):
            before = run.previousInFocusChain()
            if before is None or before is run or not page.isAncestorOf(before):
                break
            run = before
        last = run
        for _ in range(10000):
            after = last.nextInFocusChain()
            if after is None or after is run or not page.isAncestorOf(after):
                break
            last = after
        QWidget.setTabOrder(last, self.close_button)

    def release(self, page: QWidget | None = None) -> None:
        """Take the page out of the card (it is going away, or another one is taking its place)."""
        if page is not None and page is not self.page:
            return
        if self.page is not None:
            self.body.removeWidget(self.page)
            if self.close_button.parentWidget() is self.card:
                self.body.removeWidget(self.close_button)
            else:  # in the page's own row, which goes away with the page
                self.close_button.setParent(self.card)
            self.page.hide()
            self.page.setParent(None)
            self.page = None

    def hide_page(self) -> None:
        """Out of sight while another page is over it, the page itself kept for when that one is gone."""
        self.hide()

    def fit_to_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.rect())
        max_width = min(MAX_WIDTH, int(self.width() * SHARE))
        max_height = min(MAX_HEIGHT, int(self.height() * SHARE))
        width, height = max_width, max_height
        if getattr(self.page, "compact", False):
            max_height = int(self.height() * COMPACT_HEIGHT_SHARE)
            width = min(getattr(self.page, "compact_width", COMPACT_WIDTH), max_width)  # a page with long rows asks for more
            margins = self.body.contentsMargins()
            inner = width - margins.left() - margins.right()
            wanted = self.body.totalHeightForWidth(inner) if self.body.hasHeightForWidth() else self.body.sizeHint().height()
            height = min(max_height, max(wanted, self.body.minimumSize().height()))
        self.card.setGeometry(QRect((self.width() - width) // 2, (self.height() - height) // 2, width, height))

    def mousePressEvent(self, e: QMouseEvent) -> None:
        outside = not self.card.geometry().contains(e.position().toPoint())
        if outside and getattr(self.page, "backdrop_closes", True):  # a question is answered, not clicked away
            self.dismissed.emit()
        e.accept()

    def _keep_focus(self, _old: QWidget | None, new: QWidget | None) -> None:
        """Nothing behind the card may take the focus (Tab, a click) while it is up, unless a message is over it."""
        if self.isVisible() and not self.suspended() and self.page is not None and new is not None and not self.isAncestorOf(new):
            focusguard.take(self.page.focus_default)
