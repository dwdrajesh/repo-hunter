#!/bin/bash
# Test which models work on the Llama API gateway

MODELS=(
  "Llama-3.3-70B-Instruct"
  "Llama-3.3-8B-Instruct"
  "Llama-4-Maverick-17B-128E-Instruct-FP8"
  "Llama-4-Scout-17B-16E-Instruct-FP8"
  "avocado-tier4-llama_api"
  "avocado-tier5-llama_api"
  "avocado-tier5-3-llama_api"
)

BASE_URL="${OPENAI_API_BASE%/}"

echo "Testing models on $BASE_URL"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

for model in "${MODELS[@]}"; do
  printf "%-45s " "$model"

  response=$(curl -s -w "\n%{http_code}" "$BASE_URL/chat/completions" \
    -H "Authorization: Bearer $OPENAI_API_KEY" \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"$model\",\"messages\":[{\"role\":\"user\",\"content\":\"Say OK\"}],\"max_tokens\":5}" \
    2>/dev/null)

  http_code=$(echo "$response" | tail -1)
  body=$(echo "$response" | sed '$d')

  if [ "$http_code" = "200" ]; then
    content=$(echo "$body" | python3 -c "import sys,json; print(json.load(sys.stdin)['choices'][0]['message']['content'][:30])" 2>/dev/null)
    echo "✅  ($content)"
  else
    error=$(echo "$body" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('error',{}).get('message','')[:50] or d.get('detail','')[:50])" 2>/dev/null)
    echo "❌  $http_code — $error"
  fi
done

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
