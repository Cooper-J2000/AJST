"The fitting-engine base class and registry. Each engine provides: name / label — the identifier and display name. config_schema() — the model options + prior templates + sampling-parameter defaults returned to the frontend (JSON-serializable). validate_config(config) — validates the configuration's validity, returning a list of error messages (an empty list = valid). run(config, data, workdir, log, cancel_event=None) -> dict. config : the user-submitted fitting configuration. data : prepare_data()'s output (redshift + per-band CGS-front mJy data). workdir : this job's working directory (all products land here). log : the log callback; log(msg) appends one line to run.log. cancel_event : an optional threading.Event, the user-interrupt flag; when set, the engine should raise McmcInterrupted as soon as possible (see vegas_unified's implementation). Returns : {params: {name: {v, err}}, chi2, dof, bic, aic, n_steps, runtime_s}."

_ENGINES = {}


class BaseEngine:
    name = ''
    label = ''

    def config_schema(self):
        raise NotImplementedError

    def validate_config(self, config):
        'Return the list of error messages; an empty list means the configuration is valid. No validation by default.'
        return []

    def model_label(self, config):
        'Return the full fitting_results.model_name; None = use the default jet-medium naming'
        return None

    def run(self, config, data, workdir, log=None, cancel_event=None):
        raise NotImplementedError


def register(engine_cls):
    'Register an engine class (instantiated into the registry); duplicate registration under the same name raises instead of silently overwriting'
    eng = engine_cls()
    if eng.name in _ENGINES:
        raise ValueError(f"Duplicate fitting engine registration: {eng.name}")
    _ENGINES[eng.name] = eng
    return engine_cls


def get_engine(name):
    return _ENGINES.get(name)


def list_engines():
    return list(_ENGINES.values())
