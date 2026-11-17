from starlette.responses import Response

from local_platform.downloads import attachment


def test_attachment_names_survive_non_latin_and_quote_characters():
    value = attachment('rollouts/轨迹 "第1段".hdf5')
    assert value == "attachment; filename*=UTF-8''%E8%BD%A8%E8%BF%B9%20%22%E7%AC%AC1%E6%AE%B5%22.hdf5"
    # Starlette encodes headers as latin-1; a raw Chinese name would raise here.
    assert Response(headers={"Content-Disposition": value}).headers["content-disposition"] == value
