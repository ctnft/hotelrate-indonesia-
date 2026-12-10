from hotelrate.collectors.agoda.collector import AgodaCollector
from hotelrate.collectors.booking.collector import BookingCollector
from hotelrate.collectors.google_hotels.collector import GoogleHotelsCollector
from hotelrate.collectors.tiket.collector import TiketCollector
from hotelrate.collectors.traveloka.collector import TravelokaCollector
from hotelrate.collectors.trip.collector import TripCollector

__all__ = [
    "TripCollector",
    "BookingCollector",
    "GoogleHotelsCollector",
    "AgodaCollector",
    "TravelokaCollector",
    "TiketCollector",
]
