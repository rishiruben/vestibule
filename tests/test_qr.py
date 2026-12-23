import pytest

from vestibule import qr


@pytest.mark.parametrize("n", [5, 20, 40, 60, 84, 106, 122, 152, 180, 213])
def test_every_size_reads_back(n):
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    text = ("https://192.168.1.20:8443/cam#cam=living-room&token=cam_" + "aB3-_x9Z" * 40)[:n]
    g = np.array(qr.matrix(text))
    img = np.pad(np.where(g, 0, 255).astype("uint8"), 4, constant_values=255).repeat(8, 0).repeat(8, 1)
    assert cv2.QRCodeDetector().detectAndDecode(img)[0] == text


def test_shapes_and_limits():
    assert len(qr.matrix("hello")) == 21 and qr.svg("hello").startswith("<svg") and "\n" in qr.terminal("hello")
    with pytest.raises(ValueError):
        qr.matrix("x" * 214)
