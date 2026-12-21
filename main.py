import time
import scout
import guard

from database import initialize_database


def main():
    print("[CORE] Grok Core starting...")
    print("[CORE] Trading disabled - monitoring only")

    initialize_database()

    while True:
        try:
            print("[CORE] Starting SCOUT...")
            scout.main()

            print("[CORE] Starting GUARD...")
            guard.main()

            print("[CORE] Scan cycle complete")

        except Exception as error:
            print("[CORE] Cycle error:", type(error).__name__)

        print("[CORE] Waiting 60 seconds...")
        time.sleep(60)


if __name__ == "__main__":
    main()
