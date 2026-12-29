from labmanager import extractor as e

item = e.extract("HTTPS://WIKA.LINK/P0000G0J61U")
lines = item["lines"]

print("New code installed:", hasattr(e, "_JS_ACCURACY"))
print("Browser working:   ", e._renderer.available)
print("Browser used:      ", item["rendered"])
print("Final URL:         ", item["url"])
print("Accuracy found:    ", repr(e.pick_accuracy(item["details"], lines)))

with open("scan_dump.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
    f.write("\n\n--- DETAILS ---\n")
    for k, v in item["details"].items():
        f.write(f"{k} = {v}\n")