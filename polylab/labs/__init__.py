from .residual import ResidualLab
from .market_making import MarketMakingLab
from .negrisk import NegRiskLab
from .stubs import SportsOddsLab, WeatherLab, ClauseLab

ALL_LABS = [ResidualLab, MarketMakingLab, NegRiskLab,
            SportsOddsLab, WeatherLab, ClauseLab]
REGISTRY = {c.lab_id: c for c in ALL_LABS}
