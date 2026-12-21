"""Evaluator-authored positive control, separate from all model calls."""



def edits(source):
    return [dict(path=source, find='''    while args and args[0] in {"-I", "-B", "-E", "-s", "-S", "-u", "-O", "-OO", "-P"}:
        args = args[1:]''', replace='''    while args:
        flag = args[0]
        if flag in {"-W", "-X"}:
            args = args[2:]
        elif flag.startswith(("-W", "-X")) or flag in {"-I", "-B", "-E", "-s", "-S", "-u", "-O", "-OO", "-P"}:
            args = args[1:]
        else:
            break''')]
