'Extensible database models. All business tables have a metadata JSONB field so new attributes can be added later without schema changes. Reserved tables: spectra/images/fitting_results/extinction_corrections. Time convention: every time field in the whole project is naive UTC, with no timezone conversion.'
from datetime import datetime, timezone
from sqlalchemy import (
    Column, String, Float, Boolean, Text, BigInteger,
    ForeignKey, DateTime, UniqueConstraint, Index
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, relationship


def utcnow():
    'Naive UTC current time (database columns always store naive UTC)'
    return datetime.now(timezone.utc).replace(tzinfo=None)


MJD_EPOCH = datetime(1858, 11, 17)  # MJD 0 = 1858-11-17T00:00:00 UTC


def t0_to_mjd(t0):
    """naive UTC datetime → MJD（float）；None → None"""
    if t0 is None:
        return None
    return (t0 - MJD_EPOCH).total_seconds() / 86400.0


# The distance modulus' in-process cache: z bucketed at 1e-6 (for z≳0.01, dz=1e-6's μ error is far below
# the returned value's own 0.001 mag rounding; at very low z, bucket-boundary errors can reach a few mmag, scientifically negligible).
# Supports batch vectorized filling: per-row scalar astropy calls cost noticeably (341 z values ≈ 0.14 s).
_distmod_cache = {}


def _distmod_fill(z_buckets):
    'Vectorized one-shot μ computation for a batch of z bins, added to the in-process cache.'
    import numpy as np
    from astropy.cosmology import Planck18
    todo = [k for k in z_buckets if k not in _distmod_cache]
    if not todo:
        return
    vals = Planck18.distmod(np.asarray(todo, dtype=float)).value
    for k, v in zip(todo, vals):
        _distmod_cache[k] = None if not np.isfinite(v) else round(float(v), 3)


def _distmod_cached(z_bucket):
    if z_bucket not in _distmod_cache:
        _distmod_fill([z_bucket])
    return _distmod_cache[z_bucket]


def distance_modulus(redshift):
    'Compute the distance modulus μ (mag) from redshift, Planck18 cosmology; returns None without redshift.'
    if redshift is None or redshift <= 0:
        return None
    return _distmod_cached(round(float(redshift), 6))


def prewarm_distance_modulus(redshifts):
    'Batch warm-up of μ: missed z values are handed to astropy in one vectorized call (used by the list/statistics interfaces). At cold start, per-row scalar calls (341 z values ≈ 0.14 s) drop to the cost of a single vectorized call.'
    _distmod_fill({round(float(z), 6) for z in redshifts
                   if z is not None and z > 0})


def refresh_distmod(row):
    'Refresh row.gext_distmod after redshift is created/changed (None without redshift). Only assigns, does not commit.'
    row.gext_distmod = distance_modulus(getattr(row, 'redshift', None))
    return row.gext_distmod


class Base(DeclarativeBase):
    pass


# User accounts
class User(Base):
    __tablename__ = 'users'

    id            = Column(BigInteger, primary_key=True, autoincrement=True)
    username      = Column(String(64), unique=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    role          = Column(String(16), nullable=False, default='user')  # admin / user
    created_at    = Column(DateTime, default=lambda: utcnow())

    def set_password(self, password):
        from werkzeug.security import generate_password_hash
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        from werkzeug.security import check_password_hash
        return check_password_hash(self.password_hash, password)

    def to_dict(self):
        return {
            'id': self.id,
            'username': self.username,
            'role': self.role,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


# Transients
class Transient(Base):
    __tablename__ = 'transients'

    id              = Column(String(32), primary_key=True)  # e.g. EP251202a
    ra              = Column(Float, nullable=True)
    dec             = Column(Float, nullable=True)
    t0              = Column(DateTime, nullable=True)
    t0_ref          = Column(Text, nullable=True)        # The provenance basis of T0 (reference)
    t0_offset       = Column(Float, nullable=True)       # The T0 offset (seconds; positive = later, negative = earlier)
    t0_offset_ref   = Column(Text, nullable=True)        # The T0 offset's reference
    trigger_instrument = Column(String(64), nullable=True)
    redshift        = Column(Float, nullable=True)
    redshift_type   = Column(String(16), nullable=True)   # value / phot_z / upperlimit
    redshift_ref    = Column(Text, nullable=True)
    pos_error       = Column(Float, nullable=True)
    pos_error_unit  = Column(String(16), default='arcsec')
    # The positional uncertainty's confidence level (controlled values 90 / 68 / 3sigma / 1sigma; since 2026-10-12, see AJST-Data SCHEMA §2)
    pos_error_confidence = Column(String(16), nullable=True)
    pos_ref         = Column(Text, nullable=True)
    gext_ebv        = Column(Float, nullable=True)   # The CSFD dust-map E(B-V) cache at these coordinates (refreshed when coordinates change)
    gext_distmod    = Column(Float, nullable=True)  # The distance modulus μ cache for the redshift (refreshed when the redshift changes)
    comment         = Column(Text, nullable=True)
    sub_tag         = Column(JSONB, default=list)          # ["L", "S", "X"]
    tags            = Column(JSONB, default=list)          # ["fxt"]
    aliases         = Column(JSONB, default=list)          # ["GRB251202A"]
    extra_data      = Column(JSONB, default=dict)          # Arbitrary future extension fields

    created_at      = Column(DateTime, default=lambda: utcnow())
    updated_at      = Column(DateTime, default=lambda: utcnow(),
                             onupdate=lambda: utcnow())

    # Relation
    lightcurves    = relationship('Lightcurve', back_populates='transient',
                                  cascade='all, delete-orphan', lazy='dynamic')
    spectra        = relationship('Spectrum', back_populates='transient',
                                  cascade='all, delete-orphan', lazy='dynamic')
    images         = relationship('Image', back_populates='transient',
                                  cascade='all, delete-orphan', lazy='dynamic')
    fitting_results = relationship('FittingResult', back_populates='transient',
                                   cascade='all, delete-orphan', lazy='dynamic')
    extinction_corrections = relationship('ExtinctionCorrection', back_populates='transient',
                                          cascade='all, delete-orphan', lazy='dynamic')
    tags_rel       = relationship('TransientTag', back_populates='transient',
                                  cascade='all, delete-orphan')
    articles       = relationship('Article', back_populates='transient',
                                  cascade='all, delete-orphan', lazy='dynamic')
    host_galaxy    = relationship('HostGalaxy', back_populates='transient',
                                  cascade='all, delete-orphan', uselist=False)

    def to_dict(self, include_relations=False, prefetched=None, brief=False):
        "Serialization. With include_relations, per-row COUNT/lazy queries by default (acceptable for small pages); list endpoints should pass prefetched={'lc_count','spectra_count','has_host'} (aggregated in one batch by the route) to avoid N+1. With brief=True, comment/extra_data are omitted (the two account for ~88% of list-response volume and are not needed by the list/statistics/comparison pages — see the single-source endpoint for details); used only by the list endpoint."
        d = {
            'id': self.id,
            'ra': self.ra,
            'dec': self.dec,
            't0': self.t0.isoformat() if self.t0 else None,
            't0_ref': self.t0_ref,
            't0_offset': self.t0_offset,
            't0_offset_ref': self.t0_offset_ref,
            'trigger_instrument': self.trigger_instrument,
            'redshift': self.redshift,
            'redshift_type': self.redshift_type,
            'redshift_ref': self.redshift_ref,
            'pos_error': self.pos_error,
            'pos_error_unit': self.pos_error_unit,
            'pos_error_confidence': self.pos_error_confidence,
            'pos_ref': self.pos_ref,
            'sub_tag': self.sub_tag or [],
            'tags': self.tags or [],
            'aliases': self.aliases or [],
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
            'distmod': (self.gext_distmod if self.gext_distmod is not None
                        else distance_modulus(self.redshift)),
        }
        if not brief:
            d['comment'] = self.comment
            d['extra_data'] = self.extra_data or {}
        if include_relations:
            if prefetched is not None:
                d['lc_count'] = prefetched.get('lc_count', 0)
                d['spectra_count'] = prefetched.get('spectra_count', 0)
                d['has_host'] = prefetched.get('has_host', False)
            else:
                d['lc_count'] = self.lightcurves.count() if hasattr(self, 'lightcurves') else None
                d['spectra_count'] = self.spectra.count() if hasattr(self, 'spectra') else 0
                d['has_host'] = self.host_galaxy is not None
        return d


# Light-curve data
class Lightcurve(Base):
    __tablename__ = 'lightcurves'

    id            = Column(BigInteger, primary_key=True, autoincrement=True)
    transient_id  = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                           nullable=False, index=True)

    # mjd is the sole authority for observation time (= T0_MJD + time/86400 when the source has T0; NULL without T0).
    # time (seconds, relative to that source's T0) is a plot-acceleration cache column, always recomputable and overwritable from mjd.
    mjd           = Column(Float, nullable=True)
    time          = Column(Float, nullable=False)
    time_err      = Column(Float, nullable=True)
    time_unit     = Column(String(8), default='s')
    band          = Column(String(32), nullable=False)
    flux_density  = Column(Float, nullable=False)
    flux_density_err = Column(Float, nullable=True)
    flux_density_unit = Column(String(32), nullable=False)
    mag_system    = Column(String(8), nullable=True)
    gext_corr     = Column(Boolean, default=False)
    upperlimit    = Column(Boolean, default=False)
    host_subtracted = Column(Boolean, default=False)  # Whether the host galaxy has been subtracted; NULL means unknown
    gext_Alambda  = Column(Float, nullable=True)
    mag_gextcor            = Column(Float, nullable=True)   # AB magnitude after Galactic extinction correction
    mag_gextcor_err        = Column(Float, nullable=True)   # AB magnitude error after Galactic extinction correction
    flux_density_gextcor     = Column(Float, nullable=True)
    flux_density_gextcor_err = Column(Float, nullable=True)
    flux_density_gextcor_unit = Column(String(32), nullable=True)
    weights       = Column(Float, default=1.0)
    discard       = Column(Boolean, default=False)
    telescope     = Column(String(128), nullable=True)
    instrument    = Column(String(128), nullable=True)
    reference     = Column(Text, nullable=True)
    comment       = Column(Text, nullable=True)
    source        = Column(String(128), nullable=True)  # The data source (the submitting account name or import channel)

    created_at    = Column(DateTime, default=lambda: utcnow())
    updated_at    = Column(DateTime, default=lambda: utcnow(),
                           onupdate=lambda: utcnow())

    transient     = relationship('Transient', back_populates='lightcurves')

    __table_args__ = (
        Index('idx_lc_transient_band', 'transient_id', 'band'),
        Index('idx_lc_transient_time', 'transient_id', 'time'),
    )

    def to_dict(self):
        return {
            'id': self.id,
            'transient_id': self.transient_id,
            'mjd': self.mjd,
            'time': self.time,
            'time_err': self.time_err,
            'time_unit': self.time_unit,
            'band': self.band,
            'flux_density': self.flux_density,
            'flux_density_err': self.flux_density_err,
            'flux_density_unit': self.flux_density_unit,
            'mag_system': self.mag_system,
            'gext_corr': self.gext_corr,
            'upperlimit': self.upperlimit,
            'host_subtracted': self.host_subtracted,
            'gext_Alambda': self.gext_Alambda,
            'mag_gextcor': self.mag_gextcor,
            'mag_gextcor_err': self.mag_gextcor_err,
            'flux_density_gextcor': self.flux_density_gextcor,
            'flux_density_gextcor_err': self.flux_density_gextcor_err,
            'flux_density_gextcor_unit': self.flux_density_gextcor_unit,
            'weights': self.weights,
            'discard': self.discard,
            'telescope': self.telescope,
            'instrument': self.instrument,
            'reference': self.reference,
            'comment': self.comment,
            'source': self.source,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


# Related research articles
class Article(Base):
    __tablename__ = 'articles'

    id            = Column(BigInteger, primary_key=True, autoincrement=True)
    transient_id  = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    name          = Column(String(256), nullable=False)  # Short name, suggested as "first author + year"
    url           = Column(Text, nullable=False)         # The article's web link
    title         = Column(Text, nullable=True)          # The article title (may contain quotes/colons/spaces)
    bibtex        = Column(Text, nullable=True)          # BibTeX citation info (the frontend never displays it in full, copy only)
    source        = Column(String(128), nullable=True)   # The ingesting account (auto-recorded)
    created_at    = Column(DateTime, default=lambda: utcnow())
    updated_at    = Column(DateTime, default=lambda: utcnow(),
                           onupdate=lambda: utcnow())

    transient     = relationship('Transient', back_populates='articles')

    def to_dict(self):
        return {
            'id': self.id,
            'transient_id': self.transient_id,
            'name': self.name,
            'url': self.url,
            'title': self.title,
            'bibtex': self.bibtex,
            'source': self.source,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


# Filter definitions
class FilterDef(Base):
    __tablename__ = 'filters'

    id          = Column(String(32), primary_key=True)   # e.g. 'r', 'J', 'uvot-u'
    wavelength  = Column(Float, nullable=False)
    filter_type = Column(String(16), nullable=True)      # 'mean' / 'ref'
    vega2ab     = Column(Float, default=0.0)
    gext_coeff  = Column(Float, nullable=True)           # The Galactic extinction coefficient k = A_λ/E(B-V) = Rv·P92(λ)
                                                         # (silicate grains, P92's domain 10 Å–1e7 Å); out-of-domain bands such as radio are 0 (silicate extinction
                                                         # negligible, i.e. no correction applied); NULL = wavelength missing/not computable
    description = Column(Text, nullable=True)
    extra_data    = Column(JSONB, default=dict)

    def to_dict(self):
        return {
            'id': self.id,
            'wavelength': self.wavelength,
            'filter_type': self.filter_type,
            'vega2ab': self.vega2ab,
            'gext_coeff': self.gext_coeff,
            'description': self.description,
            'extra_data': self.extra_data or {},
        }


# Tags (the unified index table for primary/secondary tags)
class Tag(Base):
    "Tag index table: names + text descriptions of all primary tags (transients.tags) and secondary tags (transients.sub_tag) in the project. kind distinguishes the layers; a same-named tag can have one row in each of the primary/secondary layers. When a source's tags are created/modified, the write endpoint auto-registers missing entries (description left empty, to be filled)."
    __tablename__ = 'tags'

    id          = Column(BigInteger, primary_key=True, autoincrement=True)
    name        = Column(String(64), nullable=False)
    kind        = Column(String(8), nullable=False, default='main')  # main / sub
    description = Column(Text, nullable=True)
    color       = Column(String(16), nullable=True)     # The frontend display color
    created_at  = Column(DateTime, default=lambda: utcnow())

    __table_args__ = (
        UniqueConstraint('name', 'kind', name='uq_tags_name_kind'),
    )

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'kind': self.kind,
            'description': self.description,
            'color': self.color,
        }


class TransientTag(Base):
    __tablename__ = 'transient_tags'

    transient_id = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                          primary_key=True)
    tag_id       = Column(BigInteger, ForeignKey('tags.id', ondelete='CASCADE'),
                          primary_key=True)

    transient    = relationship('Transient', back_populates='tags_rel')
    tag          = relationship('Tag')


# Reserved / future extension tables

# Spectra
class Spectrum(Base):
    __tablename__ = 'spectra'

    id             = Column(BigInteger, primary_key=True, autoincrement=True)
    transient_id   = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                            nullable=False, index=True)
    filename       = Column(String(256), nullable=False)
    wavelength_min = Column(Float, nullable=True)
    wavelength_max = Column(Float, nullable=True)
    instrument     = Column(String(128), nullable=True)
    observation_date = Column(DateTime, nullable=True)
    file_path      = Column(Text, nullable=False)
    file_type      = Column(String(16), default='fits')  # fits / txt / csv / ecsv
    spec_type      = Column(String(16), nullable=False, default='transient',
                            server_default='transient')  # transient / host / mix
    # vacuum (vacuum wavelength) / air (air wavelength) / NULL (blank, downstream treats as air wavelength)
    wavelength_type = Column(String(8), nullable=True)
    # Secondary products (e.g. Galactic-extinction-corrected spectra) self-reference the parent original spectrum; deleting the parent cascades
    parent_id      = Column(BigInteger, ForeignKey('spectra.id', ondelete='CASCADE'),
                            nullable=True, index=True)
    extra_data       = Column(JSONB, default=dict)
    created_at     = Column(DateTime, default=lambda: utcnow())

    transient      = relationship('Transient', back_populates='spectra')

    def to_dict(self):
        ex = self.extra_data or {}
        return {
            'id': self.id,
            'transient_id': self.transient_id,
            'filename': self.filename,
            'wavelength_min': self.wavelength_min,
            'wavelength_max': self.wavelength_max,
            'instrument': self.instrument,
            'observation_date': self.observation_date.isoformat() if self.observation_date else None,
            'file_path': self.file_path,
            'file_type': self.file_type,
            'spec_type': self.spec_type,
            'wavelength_type': self.wavelength_type,
            'parent_id': self.parent_id,
            'gext_corr': bool(ex.get('gext_corr')),   # Whether a Galactic-extinction-corrected spectrum
            'gext_ebv': ex.get('gext_ebv'),
            'extra_data': ex,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


# Images
class Image(Base):
    __tablename__ = 'images'

    id             = Column(BigInteger, primary_key=True, autoincrement=True)
    transient_id   = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                            nullable=False, index=True)
    filename       = Column(String(256), nullable=False)
    band           = Column(String(32), nullable=True)
    file_path      = Column(Text, nullable=False)
    file_type      = Column(String(16), default='fits')  # fits / png / jpg
    observation_date = Column(DateTime, nullable=True)
    extra_data       = Column(JSONB, default=dict)
    created_at     = Column(DateTime, default=lambda: utcnow())

    transient      = relationship('Transient', back_populates='images')

    def to_dict(self):
        return {
            'id': self.id,
            'transient_id': self.transient_id,
            'filename': self.filename,
            'band': self.band,
            'file_path': self.file_path,
            'file_type': self.file_type,
            'observation_date': self.observation_date.isoformat() if self.observation_date else None,
            'extra_data': self.extra_data or {},
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


# Host galaxy
class HostGalaxy(Base):
    __tablename__ = 'host_galaxies'

    id            = Column(BigInteger, primary_key=True, autoincrement=True)
    transient_id  = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                           nullable=False, unique=True, index=True)
    ra            = Column(Float, nullable=True)         # Host coordinates (degrees)
    dec           = Column(Float, nullable=True)
    gext_ebv      = Column(Float, nullable=True)         # The CSFD dust-map E(B-V) cache at these coordinates (refreshed when coordinates change)
    gext_distmod  = Column(Float, nullable=True)         # The distance modulus μ cache for the redshift (refreshed when the redshift changes)
    redshift      = Column(Float, nullable=True)         # Host redshift
    redshift_err  = Column(Float, nullable=True)         # Spectroscopic redshift = 0, photometric redshift with error
    redshift_type = Column(String(16), nullable=True)    # 'spec' / 'phot'
    photometry    = Column(JSONB, default=list)          # [{band, mag, mag_err, mag_sys, source, upperlimit, gext_corr}]
                                                         # gext_corr: whether this row already had Galactic extinction correction (required on new writes;
                                                         # legacy rows missing the key are treated as false downstream)
    derived       = Column(JSONB, default=dict)          # The adopted fitting parameters (m_star/sfr/...)
    comment       = Column(Text, nullable=True)
    source        = Column(Text, nullable=True)          # Provenance citation for the host data (ETL writes
                                                         # info.host_galaxy.source verbatim; TEXT since 2026-11-22 —
                                                         # VARCHAR(128) was hit by long multi-paper citations)
    created_at    = Column(DateTime, default=lambda: utcnow())
    updated_at    = Column(DateTime, default=lambda: utcnow(),
                           onupdate=lambda: utcnow())

    transient     = relationship('Transient', back_populates='host_galaxy')

    def to_dict(self):
        return {
            'id': self.id,
            'transient_id': self.transient_id,
            'ra': self.ra,
            'dec': self.dec,
            'redshift': self.redshift,
            'redshift_err': self.redshift_err,
            'redshift_type': self.redshift_type,
            'distmod': (self.gext_distmod if self.gext_distmod is not None
                        else distance_modulus(self.redshift)),
            'photometry': self.photometry or [],
            'derived': self.derived or {},
            'comment': self.comment,
            'source': self.source,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


# Fitting results
class FittingResult(Base):
    __tablename__ = 'fitting_results'

    id           = Column(BigInteger, primary_key=True, autoincrement=True)
    transient_id = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                          nullable=False, index=True)
    model_name   = Column(String(128), nullable=False)  # e.g. 'powerlaw', 'broken_powerlaw'
    parameters   = Column(JSONB, default=dict)          # Fitting parameters
    chi_squared  = Column(Float, nullable=True)
    extra_data     = Column(JSONB, default=dict)
    created_at   = Column(DateTime, default=lambda: utcnow())

    transient    = relationship('Transient', back_populates='fitting_results')

    def to_dict(self):
        return {
            'id': self.id,
            'transient_id': self.transient_id,
            'model_name': self.model_name,
            'parameters': self.parameters or {},
            'chi_squared': self.chi_squared,
            'extra_data': self.extra_data or {},
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


# Galactic extinction correction
class ExtinctionCorrection(Base):
    __tablename__ = 'extinction_corrections'

    id           = Column(BigInteger, primary_key=True, autoincrement=True)
    transient_id = Column(String(32), ForeignKey('transients.id', ondelete='CASCADE'),
                          nullable=False, index=True)
    band         = Column(String(32), nullable=False)
    a_lambda     = Column(Float, nullable=False)        # A_lambda
    e_bv         = Column(Float, nullable=True)          # E(B-V)
    method       = Column(String(64), nullable=True)     # e.g. 'SF11', 'Planck'
    extra_data     = Column(JSONB, default=dict)
    created_at   = Column(DateTime, default=lambda: utcnow())

    transient    = relationship('Transient', back_populates='extinction_corrections')

    def to_dict(self):
        return {
            'id': self.id,
            'transient_id': self.transient_id,
            'band': self.band,
            'a_lambda': self.a_lambda,
            'e_bv': self.e_bv,
            'method': self.method,
            'extra_data': self.extra_data or {},
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }
