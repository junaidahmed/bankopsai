# IIS application pool recycle

## Symptoms
WAS recycle events, w3wp shutdown, in-process session state lost. Typically seen in InternetBanking.

## Recommended actions
Review recycle limits; move session state out of process.
