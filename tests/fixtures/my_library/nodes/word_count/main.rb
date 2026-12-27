require "json"

request = JSON.parse($stdin.readline)
count = request["inputs"]["text"].split.length
puts JSON.generate({ type: "result", outputs: { count: count } })
