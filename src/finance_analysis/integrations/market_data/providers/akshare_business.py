"""A-share business descriptions from the two AKShare company information sources."""


class AkShareBusinessProvider:
    def __init__(self, source: str):
        self.source = source

    def fetch_business_profile(self, symbol: str) -> str | None:
        import akshare as ak

        fetch = ak.stock_zyjs_ths if self.source == "ths" else ak.stock_profile_cninfo
        code = symbol.split(".")[0]
        frame = fetch(symbol=code)
        if frame.empty:
            return None
        row = frame.iloc[0]
        identity = row.get("股票代码" if self.source == "ths" else "A股代码")
        if str(identity).zfill(6) != code:
            return None
        return row.get("主营业务")
