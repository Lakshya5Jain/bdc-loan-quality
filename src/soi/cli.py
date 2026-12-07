"""Command-line entry point: `uv run soi ...`"""
from __future__ import annotations

import typer

app = typer.Typer(no_args_is_help=True, help="BDC loan-quality tracker")
build_app = typer.Typer(no_args_is_help=True, help="Build derived tables")
app.add_typer(build_app, name="build")


@app.command()
def ingest(
    all_files: bool = typer.Option(False, "--all", help="Download and load every bulk file"),
    since: str | None = typer.Option(None, help="Only files at/after this name, e.g. 2025q3"),
    only: list[str] | None = typer.Option(None, help="Specific file names, e.g. 2026_07_bdc.zip"),
    force: bool = typer.Option(False, help="Reload files even if already loaded"),
):
    """Download SEC BDC bulk zips and load raw tables, then refresh reference data."""
    from soi.db import db
    from soi.ingest.reference import build_reference
    from soi.ingest.sec_bdc import ingest as _ingest

    if not (all_files or since or only):
        raise typer.BadParameter("pass --all, --since, or --only")
    with db() as con:
        loaded = _ingest(con, since=since, only=only, force=force, log=typer.echo)
        n = build_reference(con)
        typer.echo(f"loaded {len(loaded)} file(s); ref.bdc_master has {n} BDCs")


@app.command()
def edgar(
    since: str | None = typer.Option(None, help="Reports filed after this date (default: the newest filing in the bulk data)"),
    ticker: list[str] | None = typer.Option(None, help="Only these tickers"),
    cut: bool = typer.Option(False, help="Instead: read again the filings whose holding texts the bulk file cut at 255 characters"),
    redo: bool = typer.Option(False, help="With --cut: also the filings already done"),
):
    """Read 10-Q / 10-K filings straight from EDGAR when the SEC's monthly data set is not out yet."""
    import datetime as dt

    from soi.db import db
    from soi.ingest.edgar_direct import ingest_direct, reread_cut
    from soi.ingest.reference import build_reference

    with db() as con:
        if cut:
            typer.echo(reread_cut(con, redo=redo, log=typer.echo))
            return
        ciks = None
        if ticker:
            ciks = [r[0] for r in con.execute(
                "SELECT cik FROM ref.bdc_master WHERE ticker IN (SELECT unnest(?))", [ticker]).fetchall()]
        typer.echo(ingest_direct(con, since=dt.date.fromisoformat(since) if since else None, ciks=ciks, log=typer.echo))
        build_reference(con)


@app.command()
def reference(force: bool = typer.Option(False, help="Re-download SEC reference files")):
    """Rebuild ref.bdc_master (BDC list + tickers)."""
    from soi.db import db
    from soi.ingest.reference import build_reference

    with db() as con:
        typer.echo(f"ref.bdc_master: {build_reference(con, force_download=force)} rows")


@build_app.command("holdings")
def build_holdings():
    from soi.db import db
    from soi.transform.holdings import build_holdings as _b

    with db() as con:
        typer.echo(_b(con))


@build_app.command("loans")
def build_loans():
    from soi.db import db
    from soi.transform.link_loans import build_loans as _b

    with db() as con:
        typer.echo(_b(con))


@build_app.command("signals")
def build_signals():
    from soi.db import db
    from soi.signals.bdc_rollup import build_signals as _b

    with db() as con:
        typer.echo(_b(con))


@build_app.command("fundamentals")
def build_fundamentals_cmd():
    """Income statement and balance sheet metrics per BDC-quarter (NII, coverage, leverage)."""
    from soi.db import db
    from soi.signals.fundamentals import build_fundamentals

    with db() as con:
        typer.echo(build_fundamentals(con))


@build_app.command("screen")
def build_screen():
    from soi.db import db
    from soi.signals.market import build_screen as _b

    with db() as con:
        typer.echo(_b(con))


@build_app.command("insights")
def build_insights_cmd():
    from soi.db import db
    from soi.signals.insights import build_insights as _b

    with db() as con:
        typer.echo(_b(con))


@build_app.command("stale")
def build_stale_cmd():
    """Stale-mark detector: lender disagreement on shared borrowers, generosity, and its test."""
    from soi.db import db
    from soi.signals.stale_marks import build_stale_marks

    with db() as con:
        typer.echo(build_stale_marks(con, log=typer.echo))


@build_app.command("lab")
def build_lab_cmd():
    """Strategy lab: liquidity floors and borrow costs, residual score, conviction weights, extra inputs."""
    from soi.db import db
    from soi.signals.strategy_lab import build_strategy_lab

    with db() as con:
        typer.echo(build_strategy_lab(con, log=typer.echo))


@build_app.command("forced")
def build_forced_cmd():
    """Forced-seller flags: asset coverage vs the 150% minimum, and the exit-at-a-loss test."""
    from soi.db import db
    from soi.signals.forced_sellers import build_forced_sellers

    with db() as con:
        typer.echo(build_forced_sellers(con, log=typer.echo))


@build_app.command("neighbors")
def build_neighbors_cmd():
    """Neighbours of distress: near-par borrowers that look like ones that just went bad."""
    from soi.db import db
    from soi.signals.neighbors import build_neighbors

    with db() as con:
        typer.echo(build_neighbors(con, log=typer.echo))


@build_app.command("loanvalue")
def build_loanvalue_cmd():
    """Loan value estimate: chance of a sharp write-down per position, tested on later quarters."""
    from soi.db import db
    from soi.signals.loan_value import build_loan_value

    with db() as con:
        typer.echo(build_loan_value(con, log=typer.echo))


@build_app.command("fundvalue")
def build_fundvalue_cmd():
    """Adjusted NAV per share from the loan estimate, tested on later NAV and on the stocks."""
    from soi.db import db
    from soi.signals.fund_value import build_fund_value

    with db() as con:
        typer.echo(build_fund_value(con, log=typer.echo))


@build_app.command("clean")
def build_clean_cmd():
    """Loan clean-up kept beside the loan table: one id per borrower, industry, seniority."""
    from soi.db import db
    from soi.transform.loan_enrich import build_loan_enrich

    with db() as con:
        typer.echo(build_loan_enrich(con, log=typer.echo))


@build_app.command("pressure")
def build_pressure_cmd():
    """Loans under pressure: troubled, slipping and at-risk borrowers with every lender that holds them."""
    from soi.db import db
    from soi.signals.pressure import build_pressure

    with db() as con:
        typer.echo(build_pressure(con, log=typer.echo))


@build_app.command("study")
def build_study_cmd():
    """The loan study: the market by quarter, which loans go bad, how early it shows, sectors."""
    from soi.db import db
    from soi.signals.loan_study import build_loan_study

    with db() as con:
        typer.echo(build_loan_study(con, log=typer.echo))


@build_app.command("all")
def build_all():
    from soi.db import db
    from soi.signals.bdc_rollup import build_signals
    from soi.signals.forced_sellers import build_forced_sellers
    from soi.signals.fundamentals import build_fundamentals
    from soi.signals.insights import build_insights
    from soi.signals.loan_study import build_loan_study
    from soi.signals.loan_value import build_loan_value
    from soi.signals.market import build_screen
    from soi.signals.neighbors import build_neighbors
    from soi.signals.pressure import build_pressure
    from soi.signals.stale_marks import build_stale_marks
    from soi.transform.holdings import build_holdings
    from soi.transform.link_loans import build_loans
    from soi.transform.loan_enrich import build_loan_enrich

    with db() as con:
        # the loan clean-up and the loan value read signals.bdc_manager, which the stale-mark step builds;
        # loans under pressure reads the loan value and the forced-seller flags
        for step in (build_holdings, build_loans, build_signals, build_fundamentals, build_screen, build_insights,
                     build_stale_marks, build_forced_sellers, build_neighbors, build_loan_enrich, build_loan_value,
                     build_pressure, build_loan_study):
            typer.echo(step(con))


@app.command()
def backtest(event: bool = typer.Option(True, help="Also run the filing-day (event) variant")):
    """Walk-forward backtest of every BDC-level signal on public BDC stock returns."""
    from soi.db import db
    from soi.signals.backtest import run_backtest, run_event_backtest

    with db() as con:
        typer.echo(run_backtest(con, log=typer.echo))
        if event:
            typer.echo(run_event_backtest(con, log=typer.echo))


@app.command()
def prices(
    tickers: list[str] | None = typer.Option(None, help="Limit to these tickers"),
    start: str = typer.Option("2021-01-01", help="History start date"),
):
    """Fetch daily prices/dividends for public BDCs via yfinance and compute NAV table."""
    from soi.db import db
    from soi.ingest.prices import fetch_prices

    with db() as con:
        typer.echo(fetch_prices(con, tickers=tickers, start=start))


@app.command("ixfootnotes")
def ixfootnotes(
    all_bdcs: bool = typer.Option(False, "--all", help="All BDCs, not only public ones"),
    since: str | None = typer.Option(None, help="Only filings with period >= this date"),
    limit: int | None = typer.Option(None, help="Stop after N filings"),
    keep_html: bool = typer.Option(False, help="Keep downloaded filings under data/raw/filings"),
):
    """Download filings and recover footnote links (non-accrual, PIK, affiliation) per holding."""
    from soi.db import db
    from soi.ingest.ixbrl import build_ix_footnotes

    with db() as con:
        typer.echo(build_ix_footnotes(con, public_only=not all_bdcs, since=since,
                                      keep_html=keep_html, limit=limit, log=typer.echo))


@app.command("ixfacts")
def ixfacts(
    gaps: bool = typer.Option(True, help="Filings whose tagged detail covers 50% to --hi of the reported total"),
    ticker: list[str] | None = typer.Option(None, help="Only these tickers"),
    all_bdcs: bool = typer.Option(False, "--all", help="All BDCs, not only public ones"),
    force: bool = typer.Option(False, help="Re-parse filings already done"),
    hi: float = typer.Option(0.97, help="Upper coverage bound of a gap (0.994 also takes filings 1-3% short)"),
    since: str | None = typer.Option(None, help="Only period ends at or after this date (YYYY-MM-DD)"),
):
    """Read holdings facts from the filing itself where the SEC bulk data misses rows or values
    (GSBD, Gladstone Capital)."""
    from soi.db import db
    from soi.ingest.ixbrl import build_ix_facts, gap_filings

    with db() as con:
        todo = gap_filings(con, hi=hi, public_only=not all_bdcs, since=since) if gaps else []
        if ticker:
            todo = [t for t in todo if t[2] in ticker]
        typer.echo(build_ix_facts(con, todo, log=typer.echo, force=force))


@app.command("export-static")
def export_static(
    out: str = typer.Option("web/public/data", help="Output directory (wiped first)"),
):
    """Write every API response as static JSON so the web app can be hosted without a server."""
    from pathlib import Path

    from soi.config import PROJECT_ROOT
    from soi.export_static import export_static as _export

    dest = Path(out)
    if not dest.is_absolute():
        dest = PROJECT_ROOT / dest
    _export(dest, log=typer.echo)


@app.command("export-pdf")
def export_pdf(
    base: str = typer.Option("http://localhost:5173", help="Address of the running site"),
):
    """A PDF of the overview and of each section, into web/public/data/pdf (run after export-static; the site must be running)."""
    from soi.export_pdf import export_pdf as _export

    _export(base, log=typer.echo)


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = True):
    """Run the FastAPI server."""
    import uvicorn

    uvicorn.run("api.main:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
