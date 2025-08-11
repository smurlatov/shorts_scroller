import re
import time
from typing import Optional, List

from selenium import webdriver
from selenium.common.exceptions import NoSuchElementException, TimeoutException, JavascriptException, NoSuchWindowException
from selenium.webdriver import ChromeOptions
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait


YOUTUBE_HASHTAG_SHORTS_URL = "https://www.youtube.com/hashtag/counterstrike2/shorts"


def build_driver() -> webdriver.Chrome:
    chrome_options = ChromeOptions()
    # Do NOT mute; allow audio and GPU like a real user. Avoid risky GPU flags on Windows.
    # Let Chrome use default HW acceleration; enable autoplay for audio.
    chrome_options.add_argument("--autoplay-policy=no-user-gesture-required")
    chrome_options.add_argument("--disable-extensions")
    chrome_options.add_argument("--disable-blink-features=AutomationControlled")
    chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
    chrome_options.add_experimental_option("useAutomationExtension", False)
    chrome_options.add_argument("--start-maximized")
    chrome_options.page_load_strategy = "eager"
    driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=chrome_options)
    try:
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
            "source": """
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            """
        })
    except Exception:
        pass
    return driver


def _find_clickable(driver: webdriver.Chrome, selector: str):
    # Support CSS or XPath (if starts with // or .//)
    try:
        if selector.startswith("//") or selector.startswith(".//"):
            el = driver.find_element(By.XPATH, selector)
        else:
            el = driver.find_element(By.CSS_SELECTOR, selector)
        if el.is_displayed() and el.is_enabled():
            return el
    except NoSuchElementException:
        return None
    return None


def click_if_present(driver: webdriver.Chrome, selectors: List[str], timeout_sec: float = 3.0) -> bool:
    end_time = time.time() + timeout_sec
    while time.time() < end_time:
        for sel in selectors:
            el = _find_clickable(driver, sel)
            if el is not None:
                try:
                    el.click()
                except Exception:
                    try:
                        driver.execute_script("arguments[0].click();", el)
                    except Exception:
                        continue
                return True
        time.sleep(0.2)
    return False


def handle_consent(driver: webdriver.Chrome):
    # Try common consent buttons (EN/RU) via aria-label contains and text-based XPaths
    css_selectors = [
        'button[aria-label*="Accept all"]',
        'button[aria-label*="I agree"]',
        'button[aria-label*="Agree"]',
        'button[aria-label*="Принять"]',
        'button[aria-label*="Соглас"]',
        'form[action*="consent"] button',
    ]
    xpaths = [
        "//button[contains(@aria-label,'Accept') or contains(.,'Accept')]",
        "//button[contains(@aria-label,'agree') or contains(.,'agree')]",
        "//button[contains(@aria-label,'Принять') or contains(.,'Принять')]",
        "//button[contains(@aria-label,'Соглас') or contains(.,'Соглас')]",
        "//form[contains(@action,'consent')]//button",
    ]
    try:
        # If consent is in an iframe
        iframes = driver.find_elements(By.CSS_SELECTOR, 'iframe[src*="consent"], iframe[name*="consent"]')
        for frm in iframes:
            try:
                driver.switch_to.frame(frm)
                if click_if_present(driver, css_selectors + xpaths, timeout_sec=2.0):
                    driver.switch_to.default_content()
                    return
            finally:
                try:
                    driver.switch_to.default_content()
                except Exception:
                    pass
        # Top-level
        click_if_present(driver, css_selectors + xpaths, timeout_sec=4.0)
    except Exception:
        pass
    finally:
        try:
            driver.switch_to.default_content()
        except Exception:
            pass


def open_hashtag_and_click_first_short(driver: webdriver.Chrome, url: str):
    driver.get(url)
    handle_consent(driver)
    # Robustly wait with gentle scroll to trigger lazy-loading
    anchors = []
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            anchors = driver.find_elements(By.CSS_SELECTOR, 'a[href^="/shorts/"]')
        except NoSuchWindowException:
            raise
        if anchors:
            break
        try:
            driver.execute_script("window.scrollBy(0, Math.floor(window.innerHeight*0.8));")
        except JavascriptException:
            pass
        time.sleep(0.3)
    if not anchors:
        raise TimeoutException("No shorts anchors found on hashtag page")
    first = anchors[0]
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", first)
    try:
        first.click()
    except Exception:
        driver.execute_script("arguments[0].click();", first)


def find_visible_ready_video(driver: webdriver.Chrome, wait_sec: float = 15.0):
    wait = WebDriverWait(driver, wait_sec, poll_frequency=0.2)

    def _video_ready(_):
        videos = driver.find_elements(By.TAG_NAME, "video")
        for v in videos:
            try:
                if not v.is_displayed():
                    continue
                ready_state = driver.execute_script("return arguments[0].readyState", v)
                if ready_state is None:
                    continue
                if int(ready_state) >= 1:
                    return v
            except JavascriptException:
                continue
        return False

    return wait.until(_video_ready)


def get_short_id_from_url(url: str) -> Optional[str]:
    m = re.search(r"/shorts/([^/?#]+)", url)
    return m.group(1) if m else None


def ensure_playing(driver: webdriver.Chrome, video_elem):
    try:
        driver.execute_script(
            """
            const v = arguments[0];
            if (v) {
              try { v.loop = false; } catch(e) {}
              try { v.muted = false; v.volume = 1.0; } catch(e) {}
              if (v.paused) v.play().catch(()=>{});
            }
            """,
            video_elem,
        )
    except JavascriptException:
        pass


def ensure_unmuted(driver: webdriver.Chrome, video_elem):
    # Try both direct video API and UI button toggles (multi-lingual)
    is_muted = None
    try:
        is_muted = driver.execute_script(
            """
            const v = arguments[0];
            if (v) { v.muted = false; v.volume = 1.0; }
            return v ? v.muted : null;
            """,
            video_elem,
        )
    except JavascriptException:
        is_muted = None

    # If still muted at the element level, try clicking UI toggle
    if is_muted is True:
        toggle_selectors = [
            'button[aria-label*="Unmute"]',
            'button[aria-label*="Unmuted"]',
            'button[aria-label*="Sound on"]',
            'button[aria-label*="Включить звук"]',
        ]
        click_if_present(driver, toggle_selectors, timeout_sec=1.2)


def wait_until_video_ends(driver: webdriver.Chrome, video_elem, max_cap_seconds: float = 45.0):
    try:
        driver.execute_script(
            """
            window.__ytShortEndedCount = 0;
            const v = arguments[0];
            if (v && !v.__endedHook) {
              v.addEventListener('ended', ()=>{ window.__ytShortEndedCount = (window.__ytShortEndedCount||0)+1; }, {once:false});
              v.__endedHook = true;
            }
            """,
            video_elem,
        )
    except JavascriptException:
        pass

    duration = None
    for _ in range(50):
        try:
            duration = driver.execute_script("return Number(arguments[0].duration)", video_elem)
        except JavascriptException:
            duration = None
        if duration and duration == duration and duration > 0:  # not NaN, >0
            break
        time.sleep(0.05)

    if not duration or duration != duration or duration <= 0:
        duration = 15.0

    ensure_playing(driver, video_elem)

    # Set a tight deadline based on remaining time, with a small buffer
    remaining = duration
    try:
        current_now = driver.execute_script("return Number(arguments[0].currentTime)", video_elem) or 0.0
        remaining = max(0.0, duration - current_now)
    except JavascriptException:
        pass
    deadline = time.time() + min(max_cap_seconds, max(remaining + 0.2, 2.0))
    last_progress = -1.0
    stable_ticks = 0
    near_end_threshold = 0.02

    while time.time() < deadline:
        try:
            # If native 'ended' fired, advance immediately
            const_ended_count = driver.execute_script("return Number(window.__ytShortEndedCount||0)")
            if const_ended_count and const_ended_count > 0:
                return
            ended = driver.execute_script("return arguments[0].ended === true", video_elem)
            if ended:
                return
            current = driver.execute_script("return Number(arguments[0].currentTime)", video_elem) or 0.0
            paused = driver.execute_script("return arguments[0].paused === true", video_elem)
            if paused and (duration - current) > 0.5:
                ensure_playing(driver, video_elem)
            # If at or extremely near the end, advance immediately
            if duration - current <= near_end_threshold or (duration > 0 and current / duration >= 0.999):
                return
            if abs(current - last_progress) < 0.01:
                stable_ticks += 1
                if stable_ticks >= 6:
                    ensure_playing(driver, video_elem)
                    stable_ticks = 0
            else:
                last_progress = current
                stable_ticks = 0
        except JavascriptException:
            return
        time.sleep(0.03)

    return


def go_to_next_short(driver: webdriver.Chrome, wait_change_sec: float = 1.0) -> bool:
    prev_id = get_short_id_from_url(driver.current_url)
    try:
        body = driver.find_element(By.TAG_NAME, "body")
    except NoSuchElementException:
        body = None

    def url_changed() -> bool:
        curr = get_short_id_from_url(driver.current_url)
        return curr is not None and curr != prev_id

    # 1) Single ArrowDown like a human, then wait for change
    try:
        (body or driver.switch_to.active_element).send_keys(Keys.ARROWDOWN)
    except Exception:
        pass
    end_time = time.time() + wait_change_sec
    while time.time() < end_time:
        if url_changed():
            return True
        time.sleep(0.03)

    # 2) Click a Next control once
    next_selectors = [
        'button[aria-label*="Next"]',
        'button[aria-label*="Следующ"]',
        'yt-button-shape button[aria-label*="Next"]',
        'yt-button-shape button[aria-label*="Следующ"]',
    ]
    if click_if_present(driver, next_selectors, timeout_sec=0.8):
        end_time = time.time() + wait_change_sec
        while time.time() < end_time:
            if url_changed():
                return True
            time.sleep(0.03)

    # 3) Single PageDown
    try:
        (body or driver.switch_to.active_element).send_keys(Keys.PAGE_DOWN)
    except Exception:
        pass
    end_time = time.time() + wait_change_sec
    while time.time() < end_time:
        if url_changed():
            return True
        time.sleep(0.03)

    # 4) JS wheel/scroll nudge once
    try:
        driver.execute_script("window.scrollBy(0, Math.floor(window.innerHeight*0.9));")
    except JavascriptException:
        pass
    end_time = time.time() + wait_change_sec
    while time.time() < end_time:
        if url_changed():
            return True
        time.sleep(0.03)

    # 5) Try 'j' once
    try:
        (body or driver.switch_to.active_element).send_keys("j")
    except Exception:
        pass
    end_time = time.time() + wait_change_sec
    while time.time() < end_time:
        if url_changed():
            return True
        time.sleep(0.03)

    return url_changed()


def run_forever():
    driver = None
    while True:
        if driver is None:
            driver = build_driver()
        try:
            open_hashtag_and_click_first_short(driver, YOUTUBE_HASHTAG_SHORTS_URL)
            while True:
                try:
                    video = find_visible_ready_video(driver, wait_sec=20.0)
                except TimeoutException:
                    if not go_to_next_short(driver, wait_change_sec=5.0):
                        driver.refresh()
                    continue

                ensure_playing(driver, video)
                ensure_unmuted(driver, video)
                wait_until_video_ends(driver, video)

                moved = go_to_next_short(driver)
                if not moved:
                    driver.refresh()
                    time.sleep(1.0)
                    if "/shorts/" not in driver.current_url:
                        driver.get(YOUTUBE_HASHTAG_SHORTS_URL)
                        handle_consent(driver)
                        open_hashtag_and_click_first_short(driver, YOUTUBE_HASHTAG_SHORTS_URL)
        except NoSuchWindowException:
            # Browser crashed/closed → recreate
            try:
                driver.quit()
            except Exception:
                pass
            driver = None
            time.sleep(1)
            continue
        except Exception:
            # Non-fatal: soft restart the loop with same driver
            try:
                driver.refresh()
            except Exception:
                try:
                    driver.quit()
                except Exception:
                    pass
                driver = None
                time.sleep(1)
                continue


if __name__ == "__main__":
    print("Starting Shorts scroller. Press Ctrl+C to stop.")
    try:
        run_forever()
    except KeyboardInterrupt:
        print("Stopped by user.")


