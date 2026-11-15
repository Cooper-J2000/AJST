'M3: the closure-relation α–β diagnostics (pure computation, synchronous; design spec §3-M3). Convention Fν ∝ t^(−α) ν^(−β) (pre-jet-break evolution). The coefficient table lives in the same directory\'s closure_relations.json (a module-level cache; mirroring backend/relations.json\'s approach for easy review and extension). The no-injection standard relations come from Sari+1998 / Granot & Sari 2002 / Sari, Piran & Halpern 1999; the energy-injection relations (L∝t^q parameterization) come from Racusin+2009 (ApJ 698:43) Table 1 column c, with injection=true entries\' alpha expressed as {a0, qa, b0, qb} meaning a=a0+qa·q and b=b0+qb·q: q (0≤q<1, the literature\'s common range) must be provided at call time to substitute and rank, and with q=None injection entries do not participate. Diagnostic logic: for each relation compute α_pred = a·β + b and the deviation\'s σ number σ_dev = |α_obs − α_pred| / √(σ_α² + (a·σ_β)²), ranked ascending by σ_dev; the p-irrelevant fixed-β segments (fast-cooling ν_c<ν<ν_m) additionally report the β deviation beta_dev. alpha_err/beta_err may be omitted (None/0): with a zero denominator, sigma_dev outputs null with the note "no errors provided; only the point-estimate deviation is given", where abs_dev = |α_obs − α_pred|. All outward return values (diagnose / plot_data) pass through _finite cleaning, guaranteeing no NaN/Infinity (Flask\'s jsonify would otherwise emit Infinity, which is illegal JSON). p_candidates gives two candidates per design spec §3-M2/M3: below_nuc = 2β+1 (the ν_m<ν<ν_c standard mapping) and slow_above_nuc = 2β+2 (a fallback mapping kept by the design spec, aligned with sedfit/models.py\'s p_alt_2beta_plus_2; note that in standard theory ν>ν_c corresponds to p=2β, and each relation\'s own p field gives the standard mapping).'
import ast
import json
import math
import os

_RELATIONS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               'closure_relations.json')

_cache = None


def load_table():
    "Load the closure-relation coefficient table (module-level cache). Returns {'_meta': ..., 'relations': [...]}"
    global _cache
    if _cache is None:
        with open(_RELATIONS_PATH, encoding='utf-8') as f:
            _cache = json.load(f)
    return _cache


def _p_from_expr(expr, beta):
    "Solve p from β. expr is a whitelist expression of the form '2*beta' / '2*beta+1'; returns None for None (segments where p is irrelevant). Whitelist parsing, no eval."
    if not expr:
        return None
    tree = ast.parse(expr, mode='eval')

    def _node(n):
        if isinstance(n, ast.Expression):
            return _node(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return float(n.value)
        if isinstance(n, ast.Name) and n.id == 'beta':
            return float(beta)
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Mult, ast.Add,
                                                          ast.Sub, ast.Div)):
            l, r = _node(n.left), _node(n.right)
            if isinstance(n.op, ast.Mult):
                return l * r
            if isinstance(n.op, ast.Add):
                return l + r
            if isinstance(n.op, ast.Sub):
                return l - r
            return l / r
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -_node(n.operand)
        raise ValueError(f"The p expression contains disallowed syntax: {expr!r}")

    return _node(tree)


_NO_ERR_NOTE = 'No uncertainties provided; only point-estimate deviations are given'


def _finite(obj):
    'Recursive cleaning: non-finite floats (NaN/±Infinity) → None, so jsonify outputs valid JSON'
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def _ab_of(rel, q):
    "Get the relation's (a, b) slope/intercept. For injection entries (injection=true), alpha is parameterized as {a0, qa, b0, qb}: a=a0+qa·q, b=b0+qb·q; returns None when q is None (the caller skips them accordingly; they take no part in ranking/plotting)."
    al = rel['alpha']
    if rel.get('injection') is True or 'a0' in al:
        if q is None:
            return None
        return (float(al['a0']) + float(al['qa']) * q,
                float(al['b0']) + float(al['qb']) * q)
    return float(al['a']), float(al['b'])


def _check_q(q):
    'Energy-injection index validity: 0≤q<1 (the range commonly used in the literature); out of range raises ValueError (routes convert to 400)'
    q = float(q)
    if not math.isfinite(q) or not 0.0 <= q < 1.0:
        raise ValueError(f"q (energy injection index) must satisfy 0 ≤ q < 1, got {q!r}")
    return q


def diagnose(alpha, alpha_err, beta, beta_err, q=None):
    'Closure-relation diagnostics. alpha/beta are the observed values, alpha_err/beta_err the 1σ errors (may be None/0: then sigma_dev is null and only the point-estimate deviation abs_dev is given). q: the optional energy-injection index (L∝t^q, 0≤q<1); when provided, injection entries are evaluated at q and take part in the ranking; when None, injection entries do not participate. Returns {input, ranking: [{id, label, medium, regime, segment, injection, alpha_pred, sigma_dev, abs_dev, note, beta_dev, p, ref}], best, p_candidates}'
    alpha = float(alpha)
    beta = float(beta)
    alpha_err = max(float(alpha_err or 0.0), 0.0)
    beta_err = max(float(beta_err or 0.0), 0.0)
    if q is not None:
        q = _check_q(q)

    ranking = []
    for rel in load_table()['relations']:
        ab = _ab_of(rel, q)
        if ab is None:
            continue  # An injection entry without q provided: does not take part in ranking
        a, b = ab
        alpha_pred = a * beta + b
        abs_dev = abs(alpha - alpha_pred)
        sigma = math.sqrt(alpha_err ** 2 + (a * beta_err) ** 2)
        if sigma > 0:
            sigma_dev = abs_dev / sigma
            note = None
        else:
            # No error provided: no σ number can be given, degrading to the point-estimate deviation
            sigma_dev = None
            note = _NO_ERR_NOTE
        beta_fixed = (rel.get('beta') or {}).get('fixed')
        beta_dev = (abs(beta - beta_fixed) / beta_err
                    if beta_fixed is not None and beta_err > 0 else None)
        ranking.append({
            'id': rel['id'],
            'label': rel['label'],
            'medium': rel['medium'],
            'regime': rel['regime'],
            'segment': rel['segment'],
            'injection': rel.get('injection', 'none'),
            'alpha_pred': alpha_pred,
            'sigma_dev': sigma_dev,
            'abs_dev': abs_dev,
            'note': note,
            # The β consistency check of p-irrelevant segments (fast-cooling ν_c<ν<ν_m) (fixed β=1/2)
            'beta_fixed': beta_fixed,
            'beta_dev': beta_dev,
            'p': _p_from_expr(rel.get('p'), beta),
            'ref': rel.get('ref'),
        })
    # Entries with sigma_dev null (no error provided) sort after those with σ numbers, ascending by abs_dev within the group
    ranking.sort(key=lambda r: (r['sigma_dev'] is None,
                                r['sigma_dev'] if r['sigma_dev'] is not None
                                else r['abs_dev']))
    return _finite({
        'input': {'alpha': alpha, 'alpha_err': alpha_err,
                  'beta': beta, 'beta_err': beta_err, 'q': q},
        'ranking': ranking,
        'best': ranking[0] if ranking else None,
        # The p candidates per design spec §3-M2/M3 (semantics in the module docstring)
        'p_candidates': {'below_nuc': 2.0 * beta + 1.0,
                         'slow_above_nuc': 2.0 * beta + 2.0},
    })


def plot_data(alpha, alpha_err, beta, beta_err, q=None):
    'Plotting data for the α–β diagnostic plot: theoretical-line endpoints + data points (Racusin+2009 style). q: the optional energy-injection index (L∝t^q, 0≤q<1); when provided, injection-relation lines are drawn too (the line dict carries dash=True; the plotting layer distinguishes them by dashes). Returns {point: {beta, alpha, beta_err, alpha_err}, lines: [{id, label, beta: [b1, b2], alpha: [a1, a2]}], beta_range: [bmin, bmax]}. The β axis range is taken near the data point and covers at least [0, 1.6] (the common domain of afterglow β).'
    beta = float(beta)
    alpha = float(alpha)
    if q is not None:
        q = _check_q(q)
    bmin = min(0.0, beta - 0.8)
    bmax = max(1.6, beta + 0.8)
    lines = []
    for rel in load_table()['relations']:
        ab = _ab_of(rel, q)
        if ab is None:
            continue  # An injection entry without q provided: not drawn
        a, b = ab
        dash = rel.get('injection') is True
        # Fixed-β segments (a=0 with beta.fixed) draw as vertical lines marking that β value
        beta_fixed = (rel.get('beta') or {}).get('fixed')
        if beta_fixed is not None and a == 0.0:
            lines.append({'id': rel['id'], 'label': rel['label'],
                          'beta': [beta_fixed, beta_fixed],
                          'alpha': [b, b],
                          'marker': 'point', 'dash': dash})
            continue
        lines.append({'id': rel['id'], 'label': rel['label'],
                      'beta': [bmin, bmax],
                      'alpha': [a * bmin + b, a * bmax + b],
                      'marker': 'line', 'dash': dash})
    return _finite({
        'point': {'beta': beta, 'alpha': alpha,
                  'beta_err': float(beta_err or 0.0),
                  'alpha_err': float(alpha_err or 0.0)},
        'lines': lines,
        'beta_range': [bmin, bmax],
    })


def make_plot(alpha, alpha_err, beta, beta_err, q=None):
    'Generate the α–β diagnostic plot as PNG bytes (matplotlib Agg, English labels). q: the optional energy-injection index; when provided, injection-relation lines are drawn dashed.'
    import io

    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    data = plot_data(alpha, alpha_err, beta, beta_err, q=q)
    diag = diagnose(alpha, alpha_err, beta, beta_err, q=q)
    best = diag.get('best') or {}

    fig, ax = plt.subplots(figsize=(7, 5.5))
    for ln in data['lines']:
        style = '--' if ln.get('dash') else '-'
        if ln['marker'] == 'point':
            ax.plot(ln['beta'], ln['alpha'], 's', ms=6, mfc='none',
                    label=ln['label'])
        else:
            ax.plot(ln['beta'], ln['alpha'], style, lw=1.2, alpha=0.8,
                    label=ln['label'])
    pt = data['point']
    ax.errorbar([pt['beta']], [pt['alpha']],
                xerr=[pt['beta_err']] if pt['beta_err'] > 0 else None,
                yerr=[pt['alpha_err']] if pt['alpha_err'] > 0 else None,
                fmt='o', color='k', ms=7, capsize=3, zorder=10,
                label='data')
    bmin, bmax = data['beta_range']
    ax.set_xlim(bmin, bmax)
    ax.set_xlabel(r'$\beta$  ($F_\nu \propto \nu^{-\beta}$)')
    ax.set_ylabel(r'$\alpha$  ($F_\nu \propto t^{-\alpha}$)')
    title = 'Closure relation check'
    if best:
        sd = best.get('sigma_dev')
        # Without errors provided, sigma_dev is None and the title degrades to the point-estimate deviation
        title += (f"   best: {best.get('id')} ({sd:.2f}σ)" if sd is not None
                  else f"   best: {best.get('id')} "
                       f"(|Δα|={best.get('abs_dev', 0):.2f}, no errors)")
    ax.set_title(title, fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=6.5, loc='upper left', framealpha=0.9)
    buf = io.BytesIO()
    fig.savefig(buf, format='png', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return buf.getvalue()
