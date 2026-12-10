"""Expose publication, integrity checking, and contextual reading-room actions."""
from . import intake, kit, locator, projection, semantics, verify


def configure(db):
    intake.setup(db)
    projection.setup(db)
    verify.setup(db)
    locator.setup(db)
    kit.setup(db)


ACTIONS = {
    'stage-thread-drawings': intake.stage,
    'publish-thread-index': projection.project,
    'interpret-thread-specification': locator.search,
    'check-thread-lead-residuals': verify.run,
    'record-thread-interpretation': locator.keep,
    'show-gauge-envelope': semantics.gauge_envelope,
    'compare-gauge-measurements': semantics.gauge_consistency,
    'register-gauge-pool': kit.register_pool,
    'plan-repair-kit': kit.plan_kit,
    'read-repair-kit': kit.kit_report,
    'report-kit-reading': kit.read_back,
    'list-kit-readings': kit.readback_history,
    'source-rejections': intake.rejection_report,
    'read-source-line': intake.line_at,
    'delivery-manifest': intake.manifest,
    'restore-publication': projection.restore,
    'publication-omissions': projection.omissions,
    'source-history': projection.timeline,
    'publication-coverage': projection.coverage_by_edition,
    'browse-source-scope': locator.browse,
    'read-reading-trace': locator.trace_details,
    'replay-reading-trace': locator.replay,
    'review-reading-trace': locator.review,
    'compare-lookup-window': locator.lookup_window,
    'open-reading-traces': locator.open_traces,
    'read-integrity-report': verify.inspect,
    'compare-integrity-reports': verify.compare,
    'list-integrity-reports': verify.listings,
    'open-repair-case': verify.open_case,
    'resolve-repair-case': verify.finish_case,
    'track-recurring-findings': verify.recurring_issues,
}

REPLAY_ACTIONS = set()
