import faulthandler
from pathlib import Path
with open(Path(__file__).with_name('iter3-large-stack.log'), 'w', encoding='utf-8') as stream:
    faulthandler.dump_traceback(file=stream, all_threads=False)
