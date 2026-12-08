# SYNTHETIC stand-ins for the Plaso tools

These scripts are **not Plaso** and produce **no real forensic result**. They let
the functional tests run the real Plaso adapter and run driver
(`flowline.plaso.run`) without the Plaso image: they accept the same arguments,
write files at the same places and use the same exit codes. Every file they
write is marked `"synthetic": true`.

The real engine is tested in the deployed stack (`scripts/e2e.sh`, known
dataset with expected events) and on real collections.

Behaviour switches, read from the processed input (file names only):

- a file named `FAKE_PLASO_FAIL`: log2timeline exits 1 without storage file;
- a file named `FAKE_PLASO_EXPORT_FAIL`: psort exits 1 (partial run);
- a file named `FAKE_PLASO_WARN`: pinfo reports 3 extraction warnings;
- a file named `FAKE_PLASO_SLEEP`: log2timeline sleeps 30 s (timeout, cancel).
