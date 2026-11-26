from .cvlv import CvLv
from .html_board import HtmlBoard

# config `type` -> class. Register new sources here.
REGISTRY = {
    "cvlv": CvLv,
    "html": HtmlBoard,
}
