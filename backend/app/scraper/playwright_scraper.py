from playwright.async_api import async_playwright
import asyncio
import pandas as pd
from datetime import datetime, timedelta
import re
from typing import List, Optional, Tuple
import json
import os
from app.utils.logger import logger

class PlaywrightScraper:
    def __init__(self):
        self.airlines = ["IndiGo", "Air India", "SpiceJet", "Air India Express"]
        self.airline_codes = {
            "IndiGo": "6E",
            "Air India": "AI",
            "SpiceJet": "SG",
            "Air India Express": "IX"
        }
        self.base_url = "https://www.makemytrip.com/flight/search"
        self.airport_codes = {
            "DELHI": "DEL",
            "NEW DELHI": "DEL",
            "DEL": "DEL",
            "MUMBAI": "BOM",
            "BOMBAY": "BOM",
            "BOM": "BOM",
            "BENGALURU": "BLR",
            "BANGALORE": "BLR",
            "BLR": "BLR",
            "CHENNAI": "MAA",
            "MAA": "MAA",
            "KOLKATA": "CCU",
            "CALCUTTA": "CCU",
            "CCU": "CCU",
            "HYDERABAD": "HYD",
            "HYD": "HYD",
            "PUNE": "PNQ",
            "PNQ": "PNQ",
            "GOA": "GOI",
            "GOI": "GOI",
            "AHMEDABAD": "AMD",
            "AMD": "AMD",
        }

    async def scrape(
        self,
        routes: List[Tuple[str, str]],
        airlines: Optional[List[str]] = None,
        days: int = 30
    ) -> List[dict]:
        """
        Scrape flight prices from MakeMyTrip
        
        Args:
            routes: List of (origin, destination) tuples
            airlines: Specific airlines to scrape (None = all)
            days: Number of days to scrape
            
        Returns:
            List of flight records
        """
        all_data = []
        normalized_routes = self._normalize_routes(routes)
        flights_to_scrape = self._prepare_flights(normalized_routes, days)
        
        async with async_playwright() as p:
            launch_options = {
                "headless": False,
                "slow_mo": 500,
            }
            chrome_path = "C:/Program Files/Google/Chrome/Application/chrome.exe"
            if os.path.exists(chrome_path):
                launch_options["executable_path"] = chrome_path

            browser = await p.chromium.launch(**launch_options)
            context = await browser.new_context()
            
            # MMT is sensitive to many parallel tabs and often never reaches networkidle.
            batch_size = 2
            for i in range(0, len(flights_to_scrape), batch_size):
                batch = flights_to_scrape[i:i+batch_size]
                logger.info(f"Processing batch {i//batch_size + 1} of {(len(flights_to_scrape)-1)//batch_size + 1}")
                
                tasks = [
                    self._scrape_route(
                        await context.new_page(),
                        flight['origin'],
                        flight['destination'],
                        flight['date'],
                        all_data
                    )
                    for flight in batch
                ]
                
                await asyncio.gather(*tasks, return_exceptions=True)
            
            await context.close()
            await browser.close()
        
        return all_data

    def _normalize_routes(self, routes: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
        """Convert city names from the UI into MMT airport codes."""
        normalized = []
        for origin, destination in routes:
            origin_code = self._normalize_airport(origin)
            destination_code = self._normalize_airport(destination)
            if not origin_code or not destination_code:
                logger.error(
                    f"Invalid route values: origin={origin!r}, destination={destination!r}"
                )
                continue
            normalized.append((origin_code, destination_code))
        return normalized

    def _normalize_airport(self, value: str) -> Optional[str]:
        if not value:
            return None
        cleaned = value.strip().upper()
        return self.airport_codes.get(cleaned, cleaned if len(cleaned) == 3 else None)

    def _prepare_flights(self, routes: List[Tuple[str, str]], days: int) -> List[dict]:
        """Prepare flight search list"""
        flights = []
        today = datetime.today()
        
        for origin, destination in routes:
            for day_offset in range(days):
                flight_date = (today + timedelta(days=day_offset)).strftime("%d/%m/%Y")
                flights.append({
                    'origin': origin,
                    'destination': destination,
                    'date': flight_date
                })
        
        return flights

    async def _scrape_route(self, page, origin: str, dest: str, flight_date: str, all_data: list):
        """Scrape a single route"""
        try:
            url = f"{self.base_url}?itinerary={origin}-{dest}-{flight_date}&tripType=O&paxType=A-1_C-0_I-0&intl=false&cabinClass=E"
            
            logger.info(f"Loading {origin}-{dest} {flight_date}")
            
            await page.goto(url, timeout=90000, wait_until="domcontentloaded")
            await page.wait_for_timeout(10000)
            
            # Close popup
            try:
                await page.click("button[data-cy='closeModal']", timeout=2000)
            except:
                pass
            
            await page.wait_for_timeout(1000)
            
            # Scroll to load flights
            for _ in range(3):
                await page.mouse.wheel(0, 5000)
                await page.wait_for_timeout(1000)
            
            await page.wait_for_timeout(3000)
            
            # Get flight elements
            flights = await page.query_selector_all("div.fli-list")
            
            if not flights:
                flights = await page.query_selector_all("div.listingCard")
            
            logger.info(f"Found {len(flights)} flights for {origin}-{dest}")
            
            for flight in flights:
                try:
                    text = await flight.inner_text()
                    
                    airline = self._extract_airline(text)
                    price = self._extract_price(text)
                    times = self._extract_times(text)
                    
                    if airline and price:
                        record = {
                            "Origin": origin,
                            "Destination": dest,
                            "Flight Date": flight_date,
                            "Airline": airline,
                            "Airline Code": self.airline_codes.get(airline),
                            "Price": price,
                            "Departure Time": times.get('departure'),
                            "Arrival Time": times.get('arrival'),
                            "Scraped Date": datetime.today().strftime("%d/%m/%Y"),
                            "Base Fare": int(price * 0.8),
                            "Taxes": int(price * 0.12),
                            "Surcharge": int(price * 0.08),
                        }
                        all_data.append(record)
                except Exception as e:
                    logger.error(f"Error parsing flight: {str(e)}")
                    continue
            
            await page.close()
            
        except Exception as e:
            logger.error(f"Error scraping {origin}-{dest}: {str(e)}")

    def _extract_airline(self, text: str) -> Optional[str]:
        """Extract airline name from flight text"""
        for airline in self.airlines:
            if airline.lower() in text.lower():
                return airline
        return None

    def _extract_price(self, text: str) -> Optional[int]:
        """Extract price from flight text"""
        match = re.search(r"(?:₹|Rs\.?|INR)\s?([\d,]+)", text)
        if match:
            try:
                return int(match.group(1).replace(",", ""))
            except:
                return None
        return None

    def _extract_times(self, text: str) -> dict:
        """Extract departure and arrival times"""
        times = re.findall(r"\d{2}:\d{2}", text)
        return {
            'departure': times[0] if len(times) > 0 else None,
            'arrival': times[1] if len(times) > 1 else None,
        }

    def export_to_excel(self, data: List[dict], filename: str) -> str:
        """Export data to Excel file"""
        try:
            df = pd.DataFrame(data)
            
            # Create output directory
            os.makedirs("outputs", exist_ok=True)
            
            filepath = f"outputs/{filename}.xlsx"
            
            with pd.ExcelWriter(filepath, engine='openpyxl') as writer:
                df.to_excel(writer, sheet_name="Flights", index=False)
            
            logger.info(f"Data exported to {filepath}")
            return filepath
            
        except Exception as e:
            logger.error(f"Error exporting to Excel: {str(e)}")
            raise
