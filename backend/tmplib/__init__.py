'tmplib — the backend engine layer of "template library × K-correction comparison" (design doc 02, S0/S1/S2). P0: engine loading and guards (engine/paths/guard). P1: catalog and overlay plotting (domain/mudelta/predict). P2: template-making wizard (extract/manifest/surfaces/indomain). Constraints: ST-1 (no DB session held during engine calls); A-3 (read paths never rebuild); F-50 (library.json is only ever rewritten atomically and whole via paths.write_library); POS-3 (the sole call site of engine build_template is in surfaces.py).'

from . import domain, engine, extract, guard, indomain, manifest, mudelta, \
    paths, predict, surfaces

__all__ = ["domain", "engine", "extract", "guard", "indomain", "manifest",
           "mudelta", "paths", "predict", "surfaces"]
