# Jarvis .233 local repair rehearsal

Development only. The installed .232 release and its monitoring opt-in remain unchanged.

## How it works

The Assistant page uses the existing authenticated Home Assistant household view. A control account can opt in for the current build by saying “Enable isolated repair checks” in Assist. “Disable isolated repair checks” stops discovery. Existing review cases remain available. A new source snapshot requires fresh consent.

The page shows the latest idle scan in Norway time, individual checks, recurring issues, and an active investigation if present. Regular scans run at 15-minute intervals when idle. The first two matching signals within the last 100 eligible requests and 24 hours queue an earlier check. The counters are held in memory and reset after restart or a new opt-in. Only the latest scan receipt persists across restarts for the same build and consent.

A slow reply (at least five seconds), unsuccessful request or component error can trigger a check. These counts can overlap. Jarvis never copies a request into a repair case from this monitor. A follow-up scan checks fixed fictional examples. Even a clean scan cannot establish that a real performance issue has been solved.

An identical failing example must recur at least 15 minutes later. One automatic investigation is allowed per snapshot. Qwen chooses the example, component, function and edit. A verified proposal appears at the top of the owner's Assistant page. Approving its exact case and fingerprint in Assist requests independent review only. Installation remains a separate managed release.

## Isolated exercise

The trial inserted a five-item limit in a temporary .232 source snapshot. A six-item check failed while four other examples passed. The test advanced only the isolated clock by 901 seconds. Qwen received the task, expected and actual results, and the source catalog without a human-supplied diagnosis or edit.

Two earlier runs stopped at draft validation. The revised structured response asks for one nonempty source line. Qwen then selected the affected function and produced the repair on its first attempt. The Node sandbox passed 155 original tests, reproduced the failure with the additional regression, and passed all 156 on the repaired copy. A separate test spanning ten list lengths and generator inputs failed before the repair and passed afterwards.

The real workspace and companion projection fed the dashboard JavaScript through a simulated HA websocket. Only the owner received the verified case, with matching approve and decline references. No live proposal, decision, installation or household change resulted from the exercise.

## Local checks

The frozen candidate `58141667db63a8f304d7fb3d27f0ec0ad4216624139f971d2b5aefa72ff49136` passed all 2,562 offline tests with zero skips and no off-host attempts. Household UI, agenda and monitor checks passed. A separate synthetic Assist coordinator and HA bridge check verified that two unavailable replies triggered an owner-only recheck and five healthy examples opened no case. The first bridge harness ran before the initial idle window. The corrected harness waited in simulated time for a scheduled baseline before submitting the requests.

Independent release review, managed release checks and a live HA verification are still outstanding. Do not deploy the temporary fault or its repair.
