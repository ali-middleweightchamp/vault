# Entry point for background worker process
# Will handle: outbox events, webhook retries, status polling
import threading

if __name__ == "__main__":
    print("Worker starting... (not yet implemented)", flush=True)
    # Заглушка должна жить: если процесс выйдет, Docker будет перезапускать его по кругу.
    threading.Event().wait()
