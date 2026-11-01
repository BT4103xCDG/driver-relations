"""Why did OCR / the LLM fail? Reads the nine test documents and explains every failure (OCR, classification, LLM, or a wrong value).

    python "Shared/PHC Insurance Update/scripts/ocr_check.py" [--root .data_ocr]
"""
from _common import context, llm_status, parse

args = parse(__doc__)
from dr10.eval.main import check_documents, print_report      # noqa: E402

ctx = context(args)
llm_status(ctx)
print_report(check_documents(ctx))
