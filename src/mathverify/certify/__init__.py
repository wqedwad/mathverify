"""L3 certificates: each module tests the *given claim* (handoff §4.1, "kontrol eden hesap").

`verify(ir, solution, ctx) -> LayerResult` for every module. All CAS calls go through the
sandbox. A `fail` from a certificate is hard evidence (veto); a `pass` is hard positive
evidence; `unknown` carries no weight.
"""
from . import (algebra, calculus, counting, domain, extremum, limits, trig, wordproblem, geometry,
               geometry_numeric, combinatorics, series, linalg, value_set)

MODULES = {
    "certify.algebra": algebra,
    "certify.calculus": calculus,
    "certify.counting": counting,
    "certify.domain": domain,
    "certify.extremum": extremum,
    "certify.limits": limits,
    "certify.trig": trig,
    "certify.wordproblem": wordproblem,
    "certify.geometry": geometry,
    # F2
    "certify.geometry_numeric": geometry_numeric,
    "certify.combinatorics": combinatorics,
    "certify.series": series,
    "certify.linalg": linalg,
    # DECISIONS §113: an `evaluate` question that asks about the target's value set (an aggregate, an option property);
    # chosen by the verifier from the question's form (`mathverify.question_form`), not by the task kind
    "certify.value_set": value_set,
}

# the registry keys are layer names ("certify.algebra"), not attribute names: putting them
# in __all__ made `from mathverify.certify import *` raise ModuleNotFoundError
__all__ = ["MODULES"] + [k.split(".", 1)[1] for k in MODULES]
