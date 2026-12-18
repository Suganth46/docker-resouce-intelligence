# Review resource limits

In Recommendations, expand Reclaimable limits to export JSON. CPU values in
the file are percentages of one core. Savings are the positive difference
between an explicit Docker limit and the recommendation, calculated separately
for CPU and memory. Unlimited resources contribute zero to totals.

Open a container and replay the last hour to overlay proposed limits. The
replay API also accepts minutes up to 10080. It counts samples strictly over
the limit and estimates duration until the next observation. Intervals longer
than twice the collector interval are gaps and contribute no duration.

Use Save limits on a recommendation, then run the following from the directory
containing the Compose file. Replace worker with the actual Compose service name.

```sh
python -m dri.compose_diff compose.yaml worker abc123.json > proposed.patch
git apply --check proposed.patch
```

Review the patch before applying it. The command does not write to the project.
Flow mappings, inherited service definitions and deploy limits require manual
review. The generated patch can include adjacent configuration lines, so keep
it private if the Compose file contains secrets.
