import json
import sys

with open(sys.argv[1]) as f:
    data = json.load(f)

with open("readable.json", "w") as out:
    json.dump(data, out, indent=2)

print(f"Recordings found: {data.get('numRecordings')}")
print("Full readable output written to readable.json")