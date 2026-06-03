#!/bin/bash
# Verifier entry point — writes reward.txt
cd /app

# Run test.sh and capture exit code
bash /app/tests/test.sh > /tmp/test_output.txt 2>&1
EXIT_CODE=$?

if [ $EXIT_CODE -eq 0 ]; then
    echo "1" > /app/reward.txt
else
    echo "0" > /app/reward.txt
fi

cat /tmp/test_output.txt
exit $EXIT_CODE
