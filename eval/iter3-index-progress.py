import sys, json
_iter3_frame = sys._getframe()
while _iter3_frame and _iter3_frame.f_code.co_name != "_embed_documents":
    _iter3_frame = _iter3_frame.f_back
if _iter3_frame:
    _iter3_locals = _iter3_frame.f_locals
    _iter3_docs, _iter3_batch = _iter3_locals["documents"], _iter3_locals["batch"]
    _iter3_size = _iter3_locals["batch_size"]
    _iter3_position = next((i for i in range(0, len(_iter3_docs), _iter3_size) if _iter3_docs[i:i+len(_iter3_batch)] == _iter3_batch), -1)
    from pathlib import Path as _Iter3Path
    with open(_Iter3Path(__file__).with_name("iter3-index-progress.json"), "w", encoding="utf-8") as _iter3_stream:
        json.dump({"batch": _iter3_position//_iter3_size+1, "batches": (len(_iter3_docs)+_iter3_size-1)//_iter3_size, "documents": len(_iter3_docs), "providers": _iter3_locals["self"].model.get_providers()}, _iter3_stream)
