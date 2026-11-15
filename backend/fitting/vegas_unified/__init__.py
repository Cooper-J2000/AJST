"Modified VegasAfterglow fitting program (vendored): custom MCMC wrapper + prior configurations. Derived from the author's Astro_Script/Fit/VegasAfterglow workspace, see the custom_mcmc.py module header comment."
from .custom_mcmc import (CONSTRAINTS, EXTINCTION_LAWS, JET_TYPES,
                          MEDIUM_TYPES, clean_dataframe, compute_metrics,
                          load_chain_h5, make_flux_functions, plot_corner,
                          required_params, run_mcmc, save_products)  # noqa: F401
